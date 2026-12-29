"""A turn that starts during a harness action poll keeps the original version."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
attempt = dict(id="hold", bot="fixture", prompt="hello", lease_seconds=60, config=dict(runtime="claude"))
action = dict(id="switch", action="update", harness="claude-code", synthetic=True)
old, latest = "2.1.321", "2.1.400"


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        hub = self.server
        if self.path.endswith("/runners/assignments"):
            self.reply([])
        elif self.path.endswith("/runner-harness-actions"):
            hub.poll_open.set()
            # Hold the poll until the fake child is actually reading a turn.
            end = time.monotonic() + 8
            while not hub.active.exists() and time.monotonic() < end:
                time.sleep(.02)
            if hub.active.exists():
                hub.overlap = True
                self.reply(dict(actions=[action]))
            else:
                self.reply({})
        else:
            self.reply({})

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/jobs/claim") and not hub.sent:
            if hub.poll_open.wait(5):
                hub.sent = True
                return self.reply(dict(attempt=attempt))
        elif self.path.endswith("/runners/heartbeat"):
            row = data["readiness"]["harnesses"]["claude-code"]
            hub.beats.append((row["state"], row["version"], row["pin"]))
        elif self.path.endswith("/runner-harness-actions/switch/report"):
            hub.reports.append((data["state"], hub.completed))
        elif self.path.endswith("/events"):
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/complete"):
            hub.completed = data["outcome"] == "completed"
        self.reply({})


def exercise(root, hub):
    hub.overlap, hub.sent, hub.completed = False, False, False
    hub.poll_open = threading.Event()
    hub.active = root / "running"
    hub.reports, hub.beats = [], []
    policy = dict(managed=True, latest=latest, policy="pinned", pin=old)
    cfg = dict(runner_id="sim", url=f"http://127.0.0.1:{hub.server_port}",
               synthetic_harness=True, harness_versions=dict(claude=policy),
               runtimes=dict(claude=dict(installed=True, authenticated="ready", version=old)))
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text("""
from pathlib import Path
import sys, json, time
root = Path(__file__).resolve().parents[1]
for line in sys.stdin:
    (root / "running").touch()
    end = time.monotonic() + 15
    while not (root / "finish").exists():
        assert time.monotonic() < end
        time.sleep(.02)
    print(json.dumps(dict(type="result", result="done", is_error=False)), flush=True)
    break
""")
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)

    def wait(predicate):
        end = time.monotonic() + 15
        while not predicate():
            assert worker.poll() is None and time.monotonic() < end, "missing harness turn transition"
            time.sleep(.02)

    try:
        wait(lambda: hub.reports and ("updating", old, old) in hub.beats)
        assert hub.overlap and hub.reports == [("running", False)]
        assert all(version == old for _, version, _ in hub.beats)
        (root / "finish").touch()
        wait(lambda: len(hub.reports) >= 2 and ("idle", latest, latest) in hub.beats)
        assert hub.reports == [("running", False), ("done", True)]
    finally:
        (root / "finish").touch()
        worker.terminate()
        worker.wait(timeout=10)
    assert worker.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-harness-turn-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(tmp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Synthetic turn retained its harness label across an overlapping owner poll")
