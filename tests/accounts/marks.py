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
            self.server.profiles.append({row["name"]: row["runtimes"] for row in data.get("profiles", [])})
            self.server.keys.append({kind: row["key"] for kind, row in data["readiness"]["runtimes"].items()
                                     if "key" in row})
            self.server.history.append(sorted(name for name in runtimes if not bots[name]["ready"]))
        elif self.path.endswith("/report") and "/runner-logins/" in self.path:
            self.server.results[self.path.split("/")[-2]] = data["state"]
        self.reply({})


def run(root, hub, initial, expected, kind="sign_out"):
    hub.jobs = [dict(id=f"op-{name}", kind=kind, synthetic=True, runtime=name)
                for name in runtimes if (name in initial) != (name in expected)]
    hub.history, hub.results, hub.keys, hub.profiles = [], {}, [], []
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 15
        while not (hub.history and hub.history[-1] == expected and len(hub.results) == len(hub.jobs)):
            assert worker.poll() is None and time.monotonic() < until, "missing synthetic sign-out update"
            time.sleep(.03)
        assert hub.history[0] == initial
        state = {"sign_out": "signed_out", "sign_in": "signed_in", "use_shared_key": "done"}[kind]
        assert hub.results == {r["id"]: state for r in hub.jobs}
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
assert sys.argv[1] in ("sign_in", "sign_out")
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
    # A legacy subscription switch disabled shared access. The explicit
    # choice restores only one synthetic runtime without a login child.
    key = dict(name="DEMO_API_KEY", source="shared")
    for kind in ("codex", "pi"):
        config["runtimes"][kind].update(synthetic=True, key=key)
    (root / "runner.json").write_text(json.dumps(config))
    off = root / "state-sim/_key_off.json"
    off.write_text(json.dumps(["codex", "pi"]))
    run(root, hub, ["codex"], [], "use_shared_key")
    assert hub.keys[0] == {} and hub.keys[-1] == {"codex": key}
    assert json.loads(mark.read_text()) == [] and json.loads(off.read_text()) == ["pi"]
    assert off.stat().st_mode & 0o777 == 0o600
    run(root, hub, [], [])
    assert hub.keys[0] == {"codex": key}
    mark.write_text("malformed")
    run(root, hub, [], [])
    mark.unlink()
    target = root / "separate-fixture.json"
    target.write_text('["pi"]')
    mark.symlink_to(target)
    run(root, hub, [], [])
    assert target.read_text() == '["pi"]'
    mark.unlink()

    # The same generated name follows the operator's sign-out mark over
    # restart. A non-shared profile remains independent.
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "profile", "add"]
    subprocess.run([*args, "--share-operator", "common"], capture_output=True, timeout=10, check=True)
    subprocess.run([*args, "separate"], capture_output=True, timeout=10, check=True)
    config = json.loads((root / "runner.json").read_text())
    config.pop("default_profile")
    config["bot_profiles"] = {"codex": "common", "claude": "common"}
    for kind in ("codex", "claude"):
        config["runtimes"][kind]["profiles"] = dict(separate=dict(authenticated="ready"))
    (root / "runner.json").write_text(json.dumps(config))
    run(root, hub, [], ["codex"])
    assert hub.profiles[0]["common"]["codex"]["signed_in"]
    assert not hub.profiles[-1]["common"]["codex"]["signed_in"]
    run(root, hub, ["codex"], [], "sign_in")
    assert not hub.profiles[0]["common"]["codex"]["signed_in"]
    assert hub.profiles[-1]["common"]["codex"]["signed_in"]
    for group in hub.profiles:
        assert group["common"]["claude"]["signed_in"]
        assert group["separate"]["codex"]["signed_in"]


def refused():
    job = dict(id="shared", kind="use_shared_key", runtime="codex", synthetic=True)
    label = dict(name="DEMO_API_KEY", source="shared")
    for key, profile in [(dict(label, source="terminal"), ""), (dict(label, name="bad"), ""),
                         (label, "named"), ({}, "")]:
        probe = dict(synthetic=True, installed=True, authenticated="missing", key=key)
        config = dict(synthetic_accounts=True, runtimes=dict(codex=probe))
        events = [dict(op="tick"), dict(op="answer", id="svc-auth-poll", tag="logins", status=200,
                  body=dict(logins=[dict(job, profile=profile)])), dict(op="tick"), dict(op="readiness")]
        child = subprocess.run([binary, "--accounts"], check=True, text=True, capture_output=True,
                               input=json.dumps(dict(config=config, events=events)) + "\n", timeout=10)
        result = json.loads(child.stdout)["states"]
        report, = result[2]["actions"]
        assert report["body"]["state"] == "failed" and result[2]["probe"]
        assert result[-1]["readiness"]["runtimes"]["codex"]["authenticated"] == "missing"


refused()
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
