"""Use only a fake updater. A process restart must reload its claim fence."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
current = "0.3.46"
desired = "0.3.47"


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status=200, value=None):
        payload = json.dumps({} if value is None else value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        hub = self.server
        if self.path == "/api/v2/runners/assignments":
            self.reply(value=[])
        elif self.path == f"/api/v2/runners/desired?kind={hub.kind}":
            self.reply(value=dict(version=desired, features=dict(runner_drain=True)))
        elif self.path == "/status":
            verdict = hub.verdict
            hub.answers.append(verdict)
            if verdict is None:
                self.reply(503)
            else:
                self.reply(value=verdict)
        else:
            self.reply(404)

    def do_POST(self):
        hub = self.server
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v2/runners/heartbeat":
            hub.beats.append(message)
            self.reply()
        elif self.path == "/api/v2/jobs/claim":
            hub.claims.append(message)
            self.reply(value={"attempt": None})
        elif self.path == "/update":
            hub.updates.append(message)
            if hub.kind == "docker":
                hub.verdict = dict(state="restarting", to=desired)
                self.reply(409)
            else:
                self.reply(500)
        else:
            self.reply(404)


def wait(condition):
    until = time.monotonic() + 12
    while not condition():
        assert time.monotonic() < until, "synthetic update endpoint timed out"
        time.sleep(0.02)


@contextmanager
def run(root):
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        yield
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert child.returncode == 0


def exercise(hub, root, kind):
    url = f"http://127.0.0.1:{hub.server_port}"
    hub.kind = kind
    hub.verdict = dict(state="healthy", to=current)
    hub.updates, hub.claims, hub.beats, hub.answers = [], [], [], []
    config = dict(url=url, runner_id="sim", projects_dir="bots",
                  kind="docker" if kind == "docker" else "checkout",
                  release=current, synthetic_updates=True, updater_url=url, update_poll_ms=100)
    (root / "runner.json").write_text(json.dumps(config))
    (root / "bots").mkdir()
    state = root / "state-sim"
    if kind == "docker":
        hold = state / "docker-update-hold.json"
        with run(root):
            wait(hold.is_file)
            assert json.loads(hold.read_text())["to"] == desired
            assert not hub.claims
        hub.verdict = None
        with run(root):
            wait(lambda: hub.answers.count(None) >= 2)
            assert hold.is_file() and not hub.claims
            wrong = dict(state="healthy", to="0.3.45")
            hub.verdict = wrong
            wait(lambda: hub.answers.count(wrong) >= 2)
            assert hold.is_file() and not hub.claims
            hub.verdict = dict(state="failed", to=desired)
            wait(lambda: hub.claims)
            assert not hold.exists()
        hold.write_text("unreadable")
        hub.claims.clear()
        hub.answers.clear()
        with run(root):
            wait(lambda: len(hub.answers) >= 2)
            assert not hub.claims
            hold.unlink()
            wait(lambda: hub.claims)
    else:
        status = state / "update-status.json"
        with run(root):
            wait(lambda: status.is_file() and hub.claims)
            saved = json.loads(status.read_text())
            assert saved["cause"] == "launcher" and saved["target"] == desired
        previous = len(hub.claims)
        with run(root):
            wait(lambda: len(hub.claims) > previous)
    assert hub.updates == [{"version": desired}]
    assert len(hub.beats) >= 2


with HTTPServer(("127.0.0.1", 0), Endpoint) as hub:
    server_thread = threading.Thread(target=hub.serve_forever, daemon=True)
    server_thread.start()
    try:
        for kind in ("docker", "linux"):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-update-", dir="/tmp") as tmp:
                exercise(hub, Path(tmp), kind)
    finally:
        hub.shutdown()
        server_thread.join(timeout=5)
print("Loopback update hold, restart, target matching and launcher backoff passed")
