"""A steerable synthetic turn with a real event stream and paired goal/input reads."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time

from restart import Endpoint, PI

GOAL = dict(id="objective", status="active", updated_at="before", objective="Count to two")


class Hub(Endpoint):
    def error_reply(self, status, code):
        body = json.dumps(dict(error=dict(code=code, detail="fixture", retryable=status == 503))).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        hub = self.server
        if self.path.endswith("/goal"):
            hub.goals.append(time.monotonic())
            if hub.mode == "goal" and len(hub.goals) == 3:
                hub.lost.set()
                return self.error_reply(409, "stale_lease")
            return self.answer(dict(goal=GOAL))
        if not self.path.startswith("/api/v2/runners/me/events?"):
            return self.answer([])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        serial = 1
        name, data = "ready", dict(seq=serial)
        while name:
            frame = f"id: {serial}\nevent: {name}\ndata: {json.dumps(data)}\n\n"
            self.wfile.write(frame.encode())
            self.wfile.flush()
            hub.ready.set()
            serial += 1
            name, data = hub.stream.get(timeout=20)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim") and not hub.claimed:
            hub.claimed = True
            if hub.mode == "live":
                hub.ready.wait(3)
            return self.answer(dict(attempt=dict(id="count", bot="numbers", prompt="count",
                chat_goal=GOAL, config=dict(runtime="pi"), lease_seconds=90)))
        if self.path.endswith("/inputs"):
            hub.inputs.append(time.monotonic())
            if hub.mode == "live" and len(hub.inputs) == 1:
                return self.error_reply(503, "unavailable")
            if hub.mode == "inputs" and len(hub.inputs) == 3:
                hub.lost.set()
                return self.error_reply(409, "stale_lease")
            if hub.hold:
                hub.waiting.set()
                hub.release.wait(6)
            return self.answer(dict(attempt_id="count", messages=[]))
        if self.path.endswith("/events"):
            hub.rows.extend(data["events"])
            return self.answer(dict(ack_seq=data["events"][-1]["seq"], historical=hub.lost.is_set()))
        if self.path.endswith("/complete"):
            hub.result = data
            self.answer(dict(attempt_id="count", outcome=data["outcome"], message=None,
                             filed=hub.lost.is_set()))
            hub.done.set()
            return
        self.answer({})


def live(root, hub, wait):
    def signal(kind="work", bots=("numbers",)):
        hub.stream.put(("runner", dict(kind=kind, bots=bots)))

    # Initial input request gets a 503. With a live stream the default
    # recovery check is at least twelve seconds away.
    wait(lambda: len(hub.inputs) == 2 and hub.ready.is_set())
    assert 0.90 < hub.inputs[1] - hub.inputs[0] < 3
    signal(bots=("letters",))
    signal("logins")
    time.sleep(1.4)
    assert len(hub.goals) == len(hub.inputs) == 2
    for _ in range(20):
        signal(bots=("letters", "numbers"))
        time.sleep(.08)
    time.sleep(1.4)
    count = len(hub.inputs)
    assert 3 <= count <= 5 and len(hub.goals) == count
    hub.hold = True
    hub.stream.put(("reset", {}))
    wait(hub.waiting.is_set)
    assert len(hub.goals) == len(hub.inputs) == count + 1
    # A work notice during a slow read must survive that read.
    signal()
    time.sleep(1.2)
    assert len(hub.goals) == len(hub.inputs) == count + 1
    hub.waiting.clear()
    released = time.monotonic()
    hub.release.set()
    time.sleep(.35)
    hub.release.clear()
    wait(hub.waiting.is_set)
    assert hub.inputs[-1] - released > .90
    assert len(hub.goals) == len(hub.inputs) == count + 2
    (root / "append").touch()
    wait(lambda: any(row["kind"] == "message" for row in hub.rows))
    # Output can be uploaded immediately. Completion waits for inputs
    # already handed to this turn by the server.
    assert not hub.done.wait(.35)
    hub.release.set()


def exercise(binary, mode):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, (
            ThreadingHTTPServer(("127.0.0.1", 0), Hub)) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        settings = dict(runner_id="steps", projects_dir="projects", token="synthetic",
                        url=f"http://127.0.0.1:{hub.server_port}", synthetic_events=mode == "live")
        (root / "runner.json").write_text(json.dumps(settings))
        hub.mode, hub.stream = mode, queue.Queue()
        hub.ready, hub.waiting, hub.release, hub.lost, hub.done = (threading.Event() for _ in range(5))
        hub.hold = hub.claimed = False
        hub.goals, hub.inputs, hub.rows = [], [], []
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[2] / "supervisor.py",
            "--binary", binary, "--root", root, "run"], stdout=subprocess.DEVNULL)

        def wait(condition):
            deadline = time.monotonic() + 6
            while not condition():
                assert proc.poll() is None and time.monotonic() < deadline, (
                    mode, len(hub.goals), len(hub.inputs), hub.ready.is_set(), hub.done.is_set())
                time.sleep(.01)

        try:
            if mode == "live":
                live(root, hub, wait)
            else:
                wait(hub.lost.is_set)
                time.sleep(1.4)
                assert len(hub.goals) == 3 and len(hub.inputs) == (2 if mode == "goal" else 3)
                assert not hub.done.is_set()
                (root / "append").touch()
            wait(hub.done.is_set)
            assert hub.result["outcome"] == "completed" and hub.result["text"] == "onetwo"
            assert [r["seq"] for r in hub.rows] == list(range(1, hub.result["last_seq"] + 1))
            assert [r["payload"]["text"] for r in hub.rows if r["kind"] == "delta"] == ["one", "two"]
            assert all(.90 < b - a for a, b in zip(hub.goals, hub.goals[1:]))
            assert all(a <= b for a, b in zip(hub.goals, hub.inputs))
        finally:
            hub.release.set()
            hub.stream.put((None, {}))
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
    print("paired goal/input checks and ordered output passed", mode, flush=True)
