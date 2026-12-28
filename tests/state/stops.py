"""Late delivery, queued PI messages, and renewal stops in disposable roots."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from restart import Endpoint

WHY = "Quarantined by the test hub"
BODY = "Full message " + "more synthetic details. " * 150 + "End of message"
GOAL = dict(id="continue", status="active", updated_at="first", objective="Keep working")
CLAUDE = r"""
import json, os, pathlib, sys, time
home = pathlib.Path(os.environ["HOME"])
prompt = json.loads(sys.stdin.readline())
assert "test" in prompt["message"]["content"][0]["text"]
(home / "actions").write_text("prompt\n")
while not (home / "finish").exists():
    time.sleep(.01)
for index in range(30):
    print(json.dumps(dict(type="attachment", uuid=str(index),
                          attachment=dict(type="goal_status", condition="Keep working", met=False))))
print(json.dumps(dict(type="result", result="final answer", is_error=False)), flush=True)
"""

CHILD = r"""
import json, os, pathlib, sys, time
home = pathlib.Path(os.environ["HOME"])
mode = (home / "mode").read_text()

def emit(**values):
    print(json.dumps(values), flush=True)

def finish():
    while not (home / "finish").exists():
        time.sleep(.01)
    emit(type="message_end", message=dict(role="assistant", content="final answer"))
    emit(type="agent_settled")

for line in sys.stdin:
    req = json.loads(line)
    op = req["type"]
    with (home / "actions").open("a") as log:
        print(op, file=log)
    if op == "prompt":
        emit(type="message_update", assistantMessageEvent=dict(type="text_delta", delta="first"))
        if mode in ("late", "prior"):
            finish()
    if op == "steer":
        text = req["message"]
        if mode == "queue":
            emit(type="response", command=op, id=req["id"], success=True)
        else:
            finish()
    if op == "clear_queue":
        emit(type="response", command=op, id=req["id"], success=True,
             data=dict(steering=[text], followUp=[]))
    if op == "abort":
        emit(type="agent_settled", aborted=True)
"""

CODEX = r"""
import json, os, pathlib, sys
home = pathlib.Path(os.environ["HOME"])
mode = (home / "mode").read_text()

def emit(**values):
    print(json.dumps(values), flush=True)

for line in sys.stdin:
    req = json.loads(line)
    op = req["method"]
    with (home / "actions").open("a") as log:
        print(op, file=log)
    if op == "initialize":
        emit(id=req["id"], result={})
    if op == "thread/start":
        emit(id=req["id"], result=dict(thread=dict(id="busy-thread")))
    if op == "turn/start":
        emit(id=req["id"], result=dict(turn=dict(id="busy-turn")))
        emit(method="turn/started", params=dict(threadId="busy-thread", turn=dict(id="busy-turn")))
        if mode == "drain":
            continue
        failed = dict(id="busy-turn", status="failed",
                      error=dict(message="Model overloaded", codexErrorInfo="overloaded"))
        emit(method="turn/completed", params=dict(threadId="busy-thread", turn=failed))
    if op == "turn/interrupt":
        emit(id=req["id"], result={})
        emit(method="turn/completed", params=dict(threadId="busy-thread",
             turn=dict(id="busy-turn", status="interrupted")))
"""


class StopHub(Endpoint):
    def do_GET(self):
        if self.path.endswith("/goal"):
            self.server.goals += 1
            return self.answer(dict(goal=GOAL))
        self.answer([])

    def do_POST(self):
        hub = self.server
        op = self.path.rsplit("/", 1)[-1]
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1))
        if op == "claim" and not hub.claimed:
            hub.claimed = True
            config = dict(runtime="pi")
            if hub.mode == "goals":
                return self.answer(dict(attempt=dict(id="stop", bot="fixture", config=dict(runtime="claude"),
                                      prompt="test", chat_goal=GOAL, lease_seconds=90)))
            if hub.mode == "drain":
                attempt = dict(id="stop", bot="fixture", prompt="test", chat_goal=GOAL,
                               config=dict(runtime="codex", model="synthetic-busy"), lease_seconds=90)
                return self.answer(dict(attempt=attempt, burst_lease=dict(
                    confirmed_at_ms=1, run_seconds=2, draining=False)))
            if hub.mode == "busy":
                config = dict(runtime="codex", model="synthetic-busy")
            if hub.mode in ("zero", "timeout"):
                config["max_run_minutes"] = 0 if hub.mode == "zero" else "0.025"
            return self.answer(dict(attempt=dict(id="stop", bot="fixture", config=config,
                                                 prompt="test", lease_seconds=90)))
        if op == "started":
            hub.starts.append(time.monotonic())
        if op == "inputs":
            hub.reads += 1
            hub.reading.set()
            if hub.mode == "late":
                hub.release.wait(7)
            if hub.mode in ("zero", "timeout", "busy", "goals", "drain"):
                return self.answer(dict(messages=[]))
            messages = [dict(id="note", body=BODY, from_actor="human:fixture")]
            if hub.mode == "prior":
                messages.append(dict(id="later", body="follow later", from_actor="human:fixture"))
            return self.answer(dict(messages=messages))
        if op == "renew" and hub.stop.is_set():
            if hub.mode in ("loss", "prior", "goals"):
                self.send_response(403)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            else:
                self.answer(dict(stop=True, stop_reason=WHY, lease_seconds=90))
            hub.stopped.set()
            return
        if op == "ack":
            hub.acks.append(self.path.split("/")[-2])
        if op == "events":
            hub.rows.extend(data["events"])
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "complete":
            hub.final = data
            self.answer({})
            hub.done.set()
            return
        self.answer({})


def exercise(binary, mode):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, (
            ThreadingHTTPServer(("127.0.0.1", 0), StopHub)) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(CHILD)
        (root / "fake/codex.py").write_text(CODEX)
        (root / "fake/claude.py").write_text(CLAUDE)
        (root / "mode").write_text(mode)
        (root / "actions").touch()
        path = root / "state-stops/inputs-stop.ndjson"
        if mode == "prior":
            path.parent.mkdir(mode=0o700)
            path.write_text(json.dumps(dict(id="note", phase="carried")) + "\n")
            path.chmod(0o600)
        settings = dict(runner_id="stops", projects_dir="projects", token="synthetic",
                        url=f"http://127.0.0.1:{hub.server_port}", synthetic_renew_ms=80)
        (root / "runner.json").write_text(json.dumps(settings))
        hub.mode, hub.acks, hub.rows, hub.claimed = mode, [], [], False
        hub.goals = hub.reads = 0
        hub.starts = []
        hub.reading, hub.release, hub.stop, hub.stopped, hub.done = (threading.Event() for _ in range(5))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[2] / "supervisor.py",
            "--binary", binary, "--root", root, "run"], stdout=subprocess.DEVNULL)

        def actions():
            return (root / "actions").read_text().splitlines()

        def wait(condition):
            deadline = time.monotonic() + 6
            while not condition():
                assert proc.poll() is None and time.monotonic() < deadline, (mode, actions(), hub.acks)
                time.sleep(.01)

        try:
            if mode == "drain":
                wait(hub.done.is_set)
                assert hub.goals >= 1 and actions().count("turn/start") == 1
                assert actions().count("turn/interrupt") == 1
                assert not any(action.startswith("thread/goal/") for action in actions())
                assert hub.final["outcome"] == "interrupted" and hub.final["yielded"]
                assert not any(r["kind"] == "goal" for r in hub.rows)
                assert len([r for r in hub.rows if "yielded" in r["payload"]]) == 1
                print("native goal drain without a pause request", flush=True)
                return
            if mode == "goals":
                wait(lambda: hub.reading.is_set() and actions() == ["prompt"])
                hub.stop.set()
                wait(hub.stopped.is_set)
                assert not hub.done.wait(1.3)
                (root / "finish").touch()
                wait(hub.done.is_set)
                assert hub.goals == hub.reads == 1
                rows = [row["payload"] for row in hub.rows if row["kind"] == "goal"]
                assert len(rows) == 30 and all(row["status"] == "active" for row in rows)
                assert hub.final["outcome"] == "completed" and hub.final["text"] == "final answer"
                assert not hub.acks
                print("salvaged answer without goal control after refusal", flush=True)
                return
            if mode == "busy":
                wait(lambda: any("retrying (1/5)" in row["payload"].get("error", "") for row in hub.rows))
                hub.stop.set()
                wait(hub.stopped.is_set)
                wait(hub.done.is_set)
                assert hub.final["outcome"] == "interrupted" and not hub.final.get("continues")
                assert not hub.final.get("limited")
                assert actions().count("turn/start") == 1 and actions().count("turn/interrupt") == 0
                assert sum(row["kind"] == "error" for row in hub.rows) == 1
                print("renewal stop cancels Codex overload retry", flush=True)
                return
            if mode in ("zero", "timeout"):
                wait(hub.done.is_set)
                label = "0" if mode == "zero" else "0.025"
                reasons = [row["payload"]["end_reason"] for row in hub.rows
                           if row["kind"] == "diagnostic" and "end_reason" in row["payload"]]
                assert reasons == [f"Timeout: max_run_minutes ({label} minutes)"]
                assert hub.final["outcome"] == "failed"
                if mode == "zero":
                    assert not hub.starts and not actions()
                else:
                    assert len(hub.starts) == 1 and actions().count("prompt") == 1
                    assert any(row["kind"] == "delta" for row in hub.rows)
                print("ordinary max_run_minutes passed", mode, flush=True)
                return
            wait(hub.reading.is_set)
            if mode == "late":
                (root / "finish").touch()
                wait(lambda: any(row["kind"] == "message" for row in hub.rows))
            elif mode == "queue":
                wait(lambda: hub.acks == ["note"])
            elif mode == "prior":
                wait(lambda: len(path.read_text().splitlines()) == 2)
            else:
                wait(lambda: "steer" in actions())
            hub.stop.set()
            wait(hub.stopped.is_set)
            if mode != "queue":
                assert not hub.done.wait(.3)
                if mode == "late":
                    hub.release.set()
                else:
                    (root / "finish").touch()
            wait(hub.done.is_set)
            assert actions().count("prompt") == 1
            assert [row["seq"] for row in hub.rows] == list(range(1, hub.final["last_seq"] + 1))
            notes = [row["payload"] for row in hub.rows if row["kind"] == "diagnostic"]
            if mode == "queue":
                assert actions()[:4] == ["prompt", "steer", "clear_queue", "abort"]
                assert hub.final["outcome"] == "interrupted"
                assert [note["end_reason"] for note in notes if "end_reason" in note] == [WHY]
                assert any("Stop cleared 1 queued message" in note.get("text", "") and BODY in note["text"]
                           for note in notes)
            else:
                assert hub.final["outcome"] == "completed" and hub.final["text"] == "final answer"
                owed = ["note", "later"] if mode == "prior" else ["note"]
                assert hub.final["undelivered"] == owed and not hub.acks
                assert actions().count("steer") == (1 if mode == "loss" else 0)
                phases = [json.loads(line)["phase"] for line in path.read_text().splitlines()]
                expected = ["dispatching", "steered"] if mode == "loss" else []
                assert phases == expected + ["carried"] * len(owed)
                assert BODY not in path.read_text()
        finally:
            hub.release.set()
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
    print("input settlement and stop reason passed", mode, flush=True)
