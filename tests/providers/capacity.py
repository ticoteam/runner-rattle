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
            if n == 1:
                item = dict(id="once", type="commandExecution", command="synthetic example", status="completed")
                send(method="item/completed", params=dict(threadId=session, turnId=t, item=item))
            else:
                assert prompt == ""
            turn = dict(id=t, status="failed", error=dict(message="Model overloaded", codexErrorInfo="overloaded"))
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
    assert [e["kind"] for e in events] == ["status", "tool", "error"] + ["status", "error"] * 5
    errors = [e["payload"] for e in events if e["kind"] == "error"]
    assert [e["error"] for e in errors[:5]] == [f"Model overloaded, retrying ({i}/5)" for i in range(1, 6)]
    assert errors[-1]["kind"] == "turn_failed" and "overloaded" in errors[-1]["error"]
    print("PASS idle death, started handoff failure, exit drain, five actual busy waits, continuation and clear")


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as name:
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            exercise(Path(name), hub)
        finally:
            hub.shutdown()
