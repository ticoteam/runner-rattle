"""Require a verification step before holding a synthetic bot login."""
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
runtime = dict(runtime="pi", model="tico-medium-1.1", api_key_env="DEMO_API_KEY")
bots = ["demo", "sibling"]


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            self.reply([dict(bot=b, state="active", runner_id="sim", config=runtime) for b in bots])
        else:
            self.reply({})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            hub.reports.append(body["readiness"])
        elif self.path.endswith("/jobs/claim"):
            if hub.next < 2 and len(hub.ends) == hub.next:
                ident = ["ordinary", "verify"][hub.next]
                hub.next += 1
                self.reply(dict(attempt=dict(id=ident, bot="demo", prompt="test", config=runtime,
                                             synthetic_verification=ident == "verify", lease_seconds=60)))
                return
        elif self.path.endswith("/events"):
            self.reply(dict(ack_seq=body["events"][-1]["seq"]))
            return
        elif self.path.endswith("/complete"):
            hub.ends[self.path.split("/")[-2]] = body
        self.reply({})


def exercise(root, hub):
    for name in bots:
        folder = root / "bots" / ("bot-" + name)
        folder.mkdir(parents=True)
        (folder / "AGENTS.md").write_text("synthetic")
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text("""
import json, sys
assert sys.argv[sys.argv.index("--provider") + 1] == "tico"
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        detail = json.dumps(dict(error=dict(code="unknown_key", message="only-a-marker")))
        print(json.dumps(dict(type="error", error=dict(message="401: " + detail))), flush=True)
        print(json.dumps(dict(type="agent_settled")), flush=True)
""")
    config = dict(runner_id="sim", capacity=1, synthetic_accounts=True,
                  projects_dir="bots", url=f"http://127.0.0.1:{hub.server_port}",
                  runtimes=dict(pi=dict(installed=True, authenticated="ready")),
                  grants={name: ["DEMO_API_KEY"] for name in bots})
    (root / "runner.json").write_text(json.dumps(config))
    hub.ends, hub.next, hub.reports = {}, 0, []
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 15
        while len(hub.ends) < 2:
            assert child.poll() is None and time.monotonic() < end, ("missing completion", hub.next, len(hub.ends))
            time.sleep(.05)
        assert "auth_rejected" not in hub.ends["ordinary"]
        assert hub.ends["verify"].get("auth_rejected") == dict(
            runtime="pi", reason="Account verification required"), "missing verified gateway rejection"
        while hub.reports[-1]["bots"]["demo"]["ready"]:
            assert child.poll() is None and time.monotonic() < end, ("missing readiness update", len(hub.reports))
            time.sleep(.05)
        first, last = hub.reports[0], hub.reports[-1]
        assert all(first["bots"][name]["ready"] for name in bots)
        assert last["bots"]["sibling"]["ready"] and last["bots"]["demo"]["sign_in"] == "failed"
        assert last["runtimes"]["pi"]["authenticated"] == "ready"
        assert "only-a-marker" not in json.dumps([hub.ends, hub.reports])
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert child.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-refusal-", dir="/tmp") as directory:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(directory), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Only an explicit verification failure held the affected synthetic bot")
