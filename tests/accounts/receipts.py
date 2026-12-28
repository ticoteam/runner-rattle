"""A synthetic refresh report survives a transient error and a full restart."""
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
job = dict(synthetic=True, provider="claude", subscription="plan", lease="a", revision=7)
answer = dict(lease="a", revision=7, state="succeeded")


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, status=200):
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runner-claude-logins"):
            self.server.history.append("poll")
            self.reply(dict(refreshes=[job]))
        elif self.path.endswith("/runner-claude-logins/plan/refreshed"):
            self.server.history.append(data)
            self.reply(dict(stored=True, revision=8), self.server.status)
        else:
            self.reply({})


def run(root, hub, status, finished):
    hub.history, hub.status = [], status
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 15
        while not finished(hub.history):
            assert worker.poll() is None and time.monotonic() < until, "missing synthetic plan acknowledgment"
            time.sleep(.03)
    finally:
        worker.terminate()
        worker.wait(timeout=10)
    assert worker.returncode == 0
    return hub.history


def exercise(root, hub):
    (root / "runner.json").write_text(json.dumps(dict(runner_id="sim", synthetic_accounts=True,
        url=f"http://127.0.0.1:{hub.server_port}")))
    (root / "fake").mkdir()
    (root / "fake/login.py").write_text("""
from pathlib import Path
import json, sys
assert sys.argv[1:] == ["recheck", "claude", ""]
pending = json.loads(Path("state-sim/_plan_reports.json").read_text())
assert len(pending) == 1 and pending[0]["state"] == "failed"
with open("launches", "a") as log:
    log.write("ran")
print(json.dumps(dict(synthetic=True, verified=True, rotated=True, extra="unused")))
""")
    receipt = root / "state-sim/_plan_reports.json"
    first = run(root, hub, 503, lambda rows: len(rows) >= 2)
    assert first[0] == "poll" and all(row == answer for row in first[1:])
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert json.loads(receipt.read_text()) == [dict(job, state="succeeded")]

    # Recover one verified result and a synthetic job interrupted before exit.
    pending = json.loads(receipt.read_text()) + [dict(job, lease="b", state="failed")]
    receipt.write_text(json.dumps(pending))
    second = run(root, hub, 200, lambda rows: "poll" in rows)
    assert second[-1] == "poll" and len(second) == 3
    assert answer in second and dict(answer, lease="b", state="failed") in second
    assert json.loads(receipt.read_text()) == []
    assert (root / "launches").read_text() == "ran"


with tempfile.TemporaryDirectory(prefix="runner-rattle-receipts-", dir="/tmp") as temp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(temp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Plan reports survived restart, drained before polling and stayed private")
