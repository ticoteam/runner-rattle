"""A room checkout survives a failed upload and can be reused after recovery."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"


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
        hub = self.server
        address = urlsplit(self.path)
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if address.path.endswith("/files/uploads"):
            query = parse_qs(address.query)
            aid = query["attempt"][0]
            assert query["path"] == ["reports/room.txt"] and query["bot"] == ["demo"]
            assert (hub.room / "reports/room.txt").read_bytes() == data == aid.encode()
            hub.uploads.append((aid, self.headers["Idempotency-Key"]))
            if not hub.accept:
                self.reply({}, 503)
                return
            hub.saved.add(aid)
        elif address.path.endswith("/jobs/claim"):
            if not hub.issued:
                aid = "amber"
            elif (len(hub.issued) == 1 and "amber" in hub.saved and "amber" in hub.complete
                  and not hub.room.exists()):
                aid = "violet"
            else:
                self.reply({})
                return
            hub.issued.append(aid)
            self.reply(dict(attempt=dict(id=aid, bot="demo", prompt=aid, personal=True, lease_seconds=60,
                                         config=dict(runtime="pi"), conversation=dict(id="room"))))
            return
        elif address.path.endswith("/events"):
            self.reply(dict(ack_seq=json.loads(data)["events"][-1]["seq"]))
            return
        elif address.path.endswith("/complete"):
            assert json.loads(data)["outcome"] == "completed"
            hub.complete.add(address.path.split("/")[-2])
        self.reply({})


def run(root, hub, accept):
    hub.accept = accept
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 20
        while time.monotonic() < until and child.poll() is None:
            if not accept and hub.uploads and "amber" in hub.complete:
                assert (hub.room / "reports/room.txt").read_bytes() == b"amber"
                return
            if accept and hub.saved == hub.complete == {"amber", "violet"} and not hub.room.exists():
                return
            time.sleep(.03)
        raise AssertionError("personal publication did not reach its expected state")
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)
        assert child.returncode == 0


def exercise(root, hub):
    hub.room = root / ".rattle-personal/sim/demo/room"
    hub.uploads, hub.issued, hub.saved, hub.complete = [], [], set(), set()
    shared = root / "bots/bot-demo/reports"
    shared.mkdir(parents=True)
    (shared / "room.txt").write_text("shared copy")
    (root / "runner.json").write_text(json.dumps(dict(
        runner_id="sim", capacity=1, projects_dir="bots", synthetic_files=True,
        url=f"http://127.0.0.1:{hub.server_port}")))
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text("""
import json, sys
from pathlib import Path
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        assert Path.cwd().name == "room"
        Path("reports").mkdir()
        Path("reports/room.txt").write_text("violet" if "violet" in line else "amber")
        print(json.dumps(dict(type="message_end", message=dict(role="assistant",content="ok"))),flush=True)
        print(json.dumps(dict(type="agent_settled")),flush=True)
""")
    run(root, hub, False)
    assert hub.room.is_dir() and not hub.saved
    run(root, hub, True)
    assert hub.issued == ["amber", "violet"]
    assert len(hub.uploads) >= 3 and hub.uploads[0] == hub.uploads[-2] != hub.uploads[-1]
    assert (shared / "room.txt").read_text() == "shared copy"


with tempfile.TemporaryDirectory(prefix="runner-rattle-publication-room-", dir="/tmp") as scratch:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(scratch), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Failed uploads kept their personal checkout across restart and released it before reuse")
