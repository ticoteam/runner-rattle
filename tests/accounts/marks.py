"""A synthetic operator sign-out survives the next runner session."""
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
runtimes = ("claude", "codex", "pi")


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
        if self.path.endswith("/runners/assignments"):
            self.reply([dict(state="active", bot=name, runner_id="sim",
                             config=dict(runtime=name)) for name in runtimes])
        elif self.path.endswith("/runner-logins"):
            self.reply(dict(logins=self.server.jobs))
        else:
            self.reply({})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            bots = data["readiness"]["bots"]
            self.server.history.append(sorted(name for name in runtimes if not bots[name]["ready"]))
        elif self.path.endswith("/report") and "/runner-logins/" in self.path:
            self.server.results[self.path.split("/")[-2]] = data["state"]
        self.reply({})


def run(root, hub, initial, expected, kind="sign_out"):
    hub.jobs = [dict(id=f"op-{name}", kind=kind, synthetic=True, runtime=name)
                for name in runtimes if (name in initial) != (name in expected)]
    hub.history, hub.results = [], {}
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 15
        while not (hub.history and hub.history[-1] == expected and len(hub.results) == len(hub.jobs)):
            assert worker.poll() is None and time.monotonic() < until, "missing synthetic sign-out update"
            time.sleep(.03)
        assert hub.history[0] == initial
        assert hub.results == {r["id"]: "signed_out" if kind == "sign_out" else "signed_in" for r in hub.jobs}
    finally:
        worker.terminate()
        worker.wait(timeout=10)
    assert worker.returncode == 0


def exercise(root, hub):
    for name in runtimes:
        folder = root / "projects" / f"bot-{name}"
        folder.mkdir(parents=True)
        (folder / "AGENTS.md").write_text("fixture")
    (root / "fake").mkdir()
    (root / "fake/login.py").write_text("""
from pathlib import Path
import json, sys
if sys.argv[1] == "sign_out":
    mark = Path("state-sim/_signed_out.json")
    assert sys.argv[2] in json.loads(mark.read_text())
print(json.dumps(dict(synthetic=True, verified=True)))
""")
    config = dict(runner_id="sim", url=f"http://127.0.0.1:{hub.server_port}",
                  projects_dir="projects", synthetic_accounts=True,
                  grants=dict(pi=["DEMO_API_KEY"]),
                  runtimes={name: dict(installed=True, authenticated="ready") for name in runtimes})
    (root / "runner.json").write_text(json.dumps(config))
    mark = root / "state-sim/_signed_out.json"
    run(root, hub, [], list(runtimes))
    assert json.loads(mark.read_text()) == list(runtimes) and mark.stat().st_mode & 0o777 == 0o600
    run(root, hub, list(runtimes), ["codex"], "sign_in")
    assert json.loads(mark.read_text()) == ["codex"]
    run(root, hub, ["codex"], ["codex"])
    mark.write_text("malformed")
    run(root, hub, [], [])
    mark.unlink()
    target = root / "separate-fixture.json"
    target.write_text('["pi"]')
    mark.symlink_to(target)
    run(root, hub, [], [])
    assert target.read_text() == '["pi"]'


with tempfile.TemporaryDirectory(prefix="runner-rattle-marks-", dir="/tmp") as temp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(temp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Synthetic operator sign-outs remained scoped, private and durable across restarts")
