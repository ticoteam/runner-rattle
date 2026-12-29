"""Real Codex busy waits and process handoff fences using only synthetic children."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from wire import validate_completion, validate_events, validate_start

assert __debug__
ROOT = Path(__file__).resolve().parents[2]
CHILD = r'''
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["HOME"])

def send(**row):
    print(json.dumps(row), flush=True)

def record(action):
    with (root / "trace").open("a") as f:
        print(json.dumps([action, os.getpid(), time.monotonic()]), file=f)

for line in sys.stdin:
    req = json.loads(line)
    method, args = req["method"], req.get("params", {})
    if method == "initialize":
        send(id=req["id"], result={})
    elif method == "initialized":
        continue
    elif method in ("thread/start", "thread/resume"):
        model = args["model"]
        session = "session-" + model
        if method == "thread/resume":
            assert args["threadId"] == session
        record(method + "-" + model)
        send(id=req["id"], result=dict(thread=dict(id=session)))
        n = 0
    elif method == "turn/start":
        n += 1
        assert args["threadId"] == session
        prompt = args["input"][0]["text"] if args["input"] else ""
        if n == 1:
            first = prompt
        record("prompt-" + prompt)
        t = "job-" + str(n)
        send(id=req["id"], result=dict(turn=dict(id=t)))
        send(method="turn/started", params=dict(threadId=session, turn=dict(id=t)))
        if first == "initial":
            failure = dict(message="Model overloaded", codexErrorInfo="overloaded")
            if n == 1:
                item = dict(id="once", type="commandExecution", command="synthetic example", status="completed")
                send(method="item/completed", params=dict(threadId=session, turnId=t, item=item))
                pending = dict(id="unresolved", type="commandExecution", command="fixture", processId="gone")
                send(method="item/started", params=dict(threadId=session, turnId=t, item=pending))
                # An error without a provider-side retry ends the turn
                # before turn/completed. Settle its command before retrying.
                send(method="error", params=dict(threadId=session, turnId=t, willRetry=False, error=failure))
                query = json.loads(sys.stdin.readline())
                assert query["method"] == "thread/backgroundTerminals/list"
                assert query["params"] == dict(threadId=session)
                send(id=query["id"], result=dict(data=[]))
                continue
            else:
                assert prompt == ""
            if n == 2:
                # The job-1 completion is late and must not finish job-2.
                send(method="turn/completed", params=dict(threadId=session, turn=dict(id="job-1", status="completed")))
            turn = dict(id=t, status="failed", error=failure)
        else:
            turn = dict(id=t, status="completed")
        send(method="turn/completed", params=dict(threadId=session, turn=turn))
        if first in ("idle", "handoff"):
            flag = root / ("exit-" + first)
            while not flag.exists():
                time.sleep(.01)
            record("dead-" + first)
            sys.exit(7)
        if first == "immediate":
            sys.exit(0)
'''

# Distinct bot identities avoid sharing a warm worker across these scenarios.
CASES = [("idle", "warm"), ("handoff", "warm"), ("lost", "warm"), ("immediate", "drain"),
         ("initial", "busy"), ("wrong", "busy"), ("continued", "busy"), ("cleared", "busy")]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = self.path.removeprefix("/api/v2/")
        hub = self.server
        if path == "runners/heartbeat":
            return self.answer(dict(turns_at_once=1, features=dict(capacity_continue=True)))
        if path == "jobs/claim":
            i = len(hub.done)
            if i >= len(CASES) or hub.index > i or time.monotonic() < hub.earliest:
                return self.answer({})
            hub.index += 1
            case, model = CASES[i]
            attempt = dict(id=case, bot=model, thread_id="slot-" + model, prompt=case,
                           config=dict(runtime="codex", model=model), lease_seconds=120)
            if case in ("wrong", "continued", "cleared"):
                attempt["continue_thread"] = "elsewhere" if case == "wrong" else "session-busy"
                attempt["compact_first"] = case == "wrong"
                if case == "cleared":
                    attempt["session_epoch"] = 9
            return self.answer(dict(attempt=attempt))
        if path.startswith("attempts/"):
            _, aid, op = path.split("/")
            if op == "started":
                hub.starts.append(aid)
                hub.start_rows.append(data)
                if aid == "lost":
                    # The selected child dies while the hub acknowledges start.
                    (hub.root / "exit-handoff").touch()
                    time.sleep(.5)
            if op == "events":
                hub.batches.append(data)
                hub.events.setdefault(aid, []).extend(data["events"])
                return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
            if op == "complete":
                if aid == "idle":
                    (hub.root / "exit-idle").touch()
                    hub.earliest = time.monotonic() + .5
                hub.done[aid] = data
                self.answer({})
                if len(hub.done) == len(CASES):
                    hub.end.set()
                return
        self.answer({})


def exercise(root, hub):
    hub.root, hub.events, hub.done, hub.starts = root, {}, {}, []
    hub.start_rows, hub.batches = [], []
    hub.end, hub.index, hub.earliest = Event(), 0, 0
    (root / "fake").mkdir()
    (root / "fake/codex.py").write_text(CHILD)
    url = f"http://127.0.0.1:{hub.server_port}"
    config = dict(runner_id="busy", url=url, token="synthetic", projects_dir="projects", keep_warm=True)
    (root / "runner.json").write_text(json.dumps(config))
    proc = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary",
                             Path(sys.argv[1]).resolve(), "run"], stdout=subprocess.PIPE)
    try:
        assert hub.end.wait(105), (list(hub.done), hub.starts)
        proc.terminate()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    assert hub.starts == [a for a, _ in CASES]
    trace = [json.loads(s) for s in (root / "trace").read_text().splitlines()]
    actions = [row[0] for row in trace]
    assert actions[:8] == ["thread/start-warm", "prompt-idle", "dead-idle", "thread/resume-warm",
                           "prompt-handoff", "dead-handoff", "thread/start-drain", "prompt-immediate"], actions
    assert trace[1][1] != trace[4][1]
    assert actions[8:] == ["thread/start-busy", "prompt-initial"] + ["prompt-"] * 5 + [
        "thread/resume-busy", "prompt-continued"], actions
    assert len({row[1] for row in trace[9:15]}) == 1
    for i, delay in enumerate([2, 4, 8, 16, 30]):
        assert trace[10+i][2] - trace[9+i][2] >= delay - .02
    done = hub.done
    for start in hub.start_rows:
        validate_start(start)
    for batch in hub.batches:
        validate_events(batch)
    for aid, result in done.items():
        validate_completion(result)
        assert [e["seq"] for e in hub.events.get(aid, [])] == list(range(1, result["last_seq"] + 1))
    assert [done[a]["outcome"] for a, _ in CASES] == [
        "completed", "completed", "failed", "completed", "failed", "interrupted", "completed", "interrupted"]
    assert done["initial"]["continues"] and not done["initial"].get("limited")
    assert not any(row.get("continues") for k, row in done.items() if k != "initial")
    events = hub.events["initial"]
    assert [e["kind"] for e in events] == ["status", "tool", "tool", "tool", "error"] + ["status", "error"] * 5
    tools = [e["payload"] for e in events if e["kind"] == "tool"]
    assert [(row["turn_id"], row["item_id"], row["status"]) for row in tools] == [
        ("job-1", "once", "completed"), ("job-1", "unresolved", "started"),
        ("job-1", "unresolved", "interrupted")]
    errors = [e["payload"] for e in events if e["kind"] == "error"]
    assert [e["error"] for e in errors[:5]] == [f"Model overloaded, retrying ({i}/5)" for i in range(1, 6)]
    assert errors[-1]["kind"] == "turn_failed" and "overloaded" in errors[-1]["error"]
    print("PASS idle death, started handoff failure, exit drain, five actual busy waits, continuation and clear")


CLAUDE = r'''
import json, os, sys
from pathlib import Path

def emit(**frame):
    print(json.dumps(frame), flush=True)

prompt = json.loads(sys.stdin.readline())["message"]["content"][0]["text"]
resumed = "--resume" in sys.argv
assert prompt == ("continue" if resumed else "acted")
if resumed:
    assert sys.argv[sys.argv.index("--resume")+1] == "capacity-session"
with (Path(os.environ["HOME"]) / "trace").open("a") as log:
    print(prompt, file=log)
emit(type="system", subtype="init", session_id="capacity-session")
if resumed:
    emit(type="result", result="finished")
else:
    emit(type="assistant", message=dict(content=[dict(type="text", text="Generated a test receipt")]))
    emit(type="result", is_error=True, result="Selected model is at capacity. Please try a different model.")
sys.stdin.read()
'''


class CapacityHub(Handler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1, features=dict(capacity_continue=hub.enabled)))
        if op == "claim":
            if len(hub.done) != hub.index or hub.index == len(hub.order):
                return self.answer({})
            case = hub.order[hub.index]
            hub.index += 1
            claim = dict(id=case, bot="absent" if case == "absent" else "active", prompt=case,
                         config=dict(runtime="claude", model="fixture", session="bot",
                                     fallback=dict(harness="pi", model="fixture")),
                         run_failure=True, lease_seconds=90)
            if case != "acted":
                claim["continue_thread"] = "capacity-session"
            return self.answer(dict(attempt=claim))
        if op == "started":
            hub.starts.append((aid, data))
        if op == "events":
            hub.events.setdefault(aid, []).extend(data["events"])
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "complete":
            hub.done[aid] = data
            self.answer({})
            if len(hub.done) == len(hub.order):
                hub.end.set()
            return
        self.answer({})


def busy_after_message(enabled):
    import sqlite3
    from contextlib import closing
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as name,
          ThreadingHTTPServer(("127.0.0.1", 0), CapacityHub) as hub):
        root = Path(name)
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        (root / "fake/pi.py").write_text(
            'from pathlib import Path\nPath(__file__).with_name("unexpected").touch()\n')
        hub.index, hub.done, hub.starts, hub.events, hub.end = 0, {}, [], {}, Event()
        hub.enabled = enabled
        hub.order = ["acted", "absent", "continue"] if enabled else ["acted"]
        cfg = dict(runner_id="typed", token="synthetic", projects_dir="projects", keep_warm=False,
                   url=f"http://127.0.0.1:{hub.server_port}")
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary",
                                 Path(sys.argv[1]).resolve(), "run"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(25), ("Claude busy", enabled, hub.index, len(hub.done))
        finally:
            proc.terminate()
            try:
                assert proc.wait(timeout=10) == 0
            finally:
                hub.shutdown()
        assert [aid for aid, _ in hub.starts] == hub.order
        for _, row in hub.starts:
            validate_start(row)
        for aid, row in hub.done.items():
            validate_completion(row)
            assert not row.get("limited") and not row.get("fallback")
            assert row.get("continues", False) == (enabled and aid == "acted")
            if aid in hub.events:
                validate_events(dict(events=hub.events[aid]))
        assert hub.done["acted"]["outcome"] == "failed"
        assert hub.done["acted"]["failure"]["capacity"]
        if enabled:
            assert hub.done["absent"]["outcome"] == "interrupted"
            assert any(e["kind"] == "error" and "could not be resumed" in e["payload"]["error"]
                       for e in hub.events["absent"])
            assert hub.done["continue"]["outcome"] == "completed" and hub.done["continue"]["text"] == "finished"
        assert not (root / "fake/unexpected").exists()
        assert (root / "trace").read_text().splitlines() == [key for key in hub.order if key != "absent"]
        with closing(sqlite3.connect(root / "state-typed/runner.sqlite")) as db:
            saved = db.execute("SELECT bot,thread FROM sessions").fetchall()
        assert saved == [("active", "capacity-session")]
        print("PASS acted Claude retains the primary thread with continuation", enabled)


for negotiated in (False, True):
    busy_after_message(negotiated)


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as name:
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            exercise(Path(name), hub)
        finally:
            hub.shutdown()
