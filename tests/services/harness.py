"""Wake a synthetic harness action poll beside real loopback heartbeats."""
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
release = threading.Event()
announced = threading.Event()
stop = threading.Event()
states = []
reports = []


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value):
        raw = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
            self.wfile.flush()
            if release.wait(15):
                self.wfile.write(b'id: 2\nevent: runner\ndata: {"kind":"harness_actions"}\n\n')
                self.wfile.flush()
                announced.set()
            stop.wait(12)
        elif self.path.endswith("/runner-harness-actions"):
            action = "unpin" if release.is_set() else "pin"
            request = dict(id=action, action=action, harness="claude-code", synthetic=True)
            self.reply(dict(actions=[request, request]))
        elif self.path.endswith("/runners/assignments"):
            self.reply([])
        else:
            self.reply({})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            row = body["readiness"].get("harnesses", {}).get("claude-code", {})
            if row:
                states.append((row["pinned"], row["pin"], row["version"]))
            self.reply(dict(relay_hints_v1=True))
        elif "/runner-harness-actions/" in self.path:
            reports.append((self.path.split("/")[-2], body["state"]))
            self.reply({})
        else:
            self.reply({})


def exercise(root, hub):
    policy = dict(managed=True, latest="2.1.321")
    cfg = dict(runner_id="sim", url=f"http://127.0.0.1:{hub.server_port}",
               synthetic_events=True, synthetic_harness=True,
               harness_versions=dict(claude=policy),
               runtimes=dict(claude=dict(version="2.1.321", installed=True, authenticated="ready")))
    (root / "runner.json").write_text(json.dumps(cfg))
    proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)

    def wait(predicate, timeout):
        end = time.monotonic() + timeout
        while not predicate():
            assert proc.poll() is None and time.monotonic() < end, "missing fixture harness acknowledgment"
            time.sleep(.02)

    try:
        wait(lambda: reports and states and states[-1] == (True, "2.1.321", "2.1.321"), 12)
        assert reports == [("pin", "done")]
        release.set()
        assert announced.wait(2)
        wait(lambda: len(reports) >= 2 and states[-1] == (False, "", "2.1.321"), 4)
        assert reports == [("pin", "done"), ("unpin", "done")]
    finally:
        stop.set()
        proc.terminate()
        proc.wait(timeout=10)
    assert proc.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-harness-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(tmp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Loopback event woke the owner action poll and changed only fixture labels")
