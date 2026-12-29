"""Exercise legacy capacity retirement and a server-requested pause."""
import json
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value):
        raw = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.respond([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            hub.offered.append(data["capacity"])
            self.respond(dict(turns_at_once=hub.limit))
            hub.heard.set()
        elif self.path.endswith("/jobs/claim"):
            hub.claim.set()
            self.respond({})
        else:
            self.respond({})


def roundtrip(root, hub, limit, expected):
    hub.heard = threading.Event()
    hub.claim = threading.Event()
    hub.offered = []
    hub.limit = limit
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary,
                               "run", "--config=custom.json"],
                              stdout=subprocess.DEVNULL)
    try:
        assert hub.heard.wait(10) and set(hub.offered) == {expected}
        with (root / "state-test/lock").open("r+") as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError("running registration accepted another lock")
        if limit == 0:
            assert not hub.claim.wait(0.6) and worker.poll() is None
        else:
            assert hub.claim.wait(5)
    finally:
        worker.terminate()
        assert worker.wait(timeout=10) == 0
    with (root / "state-test/lock").open("r+") as probe:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)


def sizing(root, hub):
    config = dict(runner_id="test", url=f"http://127.0.0.1:{hub.server_port}", capacity=4,
                  projects_dir="bots", fixture_machine=dict(cpu_count=2, memory_bytes=4 * 2**30),
                  preserve=["new", "settings"])
    path = root / "custom.json"
    path.write_text(json.dumps(config))
    directory = root / "state-test"
    directory.mkdir()
    with (directory / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = subprocess.run([sys.executable, supervisor, "--root", root, "--binary", binary,
                                 "--config", path.name, "run"], capture_output=True, text=True, timeout=5)
        assert result.returncode == 1 and "another runner" in result.stderr
        assert json.loads(path.read_text()) == config
    roundtrip(root, hub, 0, 10)
    saved = json.loads(path.read_text())
    assert saved == dict(config, capacity="auto", capacity_auto=True)
    assert path.stat().st_mode & 0o777 == 0o600
    saved["capacity"] = 4
    path.write_text(json.dumps(saved))
    roundtrip(root, hub, None, 4)
    assert json.loads(path.read_text()) == saved
    assert not (root / "runner.json").exists()


with tempfile.TemporaryDirectory(prefix="runner-rattle-size-", dir="/tmp") as folder:
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        try:
            sizing(Path(folder), hub)
        finally:
            hub.shutdown()
            thread.join(timeout=5)
print("Synthetic capacity retirement, pause, explicit reset and restart passed")
