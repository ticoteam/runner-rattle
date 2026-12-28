"""Named synthetic login cannot complete on a replaced registration or home."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
switch = dict(id="change", kind="switch", profile="work", runtime="claude", synthetic=True)


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, frame):
        data = json.dumps(frame).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.endswith("/runner-logins"):
            start = getattr(self.server, "start", None)
            if start is not None and not start.exists():
                return self.reply(dict(logins=[]))
            self.reply(dict(logins=[switch]))
        elif self.path.endswith("/runners/assignments"):
            self.reply([])
        else:
            self.reply({})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runner-logins/change/report"):
            if body["state"] == "finishing":
                self.server.update()
            self.server.states.append(body["state"])
            return self.reply(dict(state=body["state"]))
        if self.path.endswith("/runners/heartbeat") and hasattr(self.server, "start"):
            self.server.reports.append(body.get("profiles", []))
            return self.reply(dict(subscription_accounts=True))
        self.reply({})


def exercise(root, hub):
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "--config=fixture.json"]
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(root / "outside"))
    config = root / "fixture.json"
    settings = dict(synthetic_accounts=True, runner_id="fixture", operator="original",
                    url=f"http://127.0.0.1:{hub.server_port}",
                    runtimes=dict(claude=dict(installed=True, profiles=dict(work=dict(authenticated="missing")))))
    config.write_text(json.dumps(settings))
    (root / "fake").mkdir()
    (root / "fake/login.py").write_text("""
from pathlib import Path
import json, os, sys, time
root = Path(__file__).resolve().parents[1]
assert sys.argv[1] in ("login", "switch", "status") and sys.argv[2:] == ["claude", "work"]
assert "CLAUDE_CONFIG_DIR" not in os.environ
assert Path.cwd() == root / "profiles/work"
assert Path.home() == Path.cwd() / "claude"
with (root / "launch").open("a") as log:
    print(sys.argv[1], file=log)
if sys.argv[1] == "status":
    started = root / "started"
    if not started.exists():
        print(json.dumps(dict(synthetic=True, loggedIn=True, email="old@example.test")), flush=True)
        started.touch()
        time.sleep(12)
    else:
        print(json.dumps(dict(synthetic=True, loggedIn=True, email="new@example.test")))
    sys.exit()
if (root / "replace").exists():
    Path("claude").rename("previous")
    Path("claude").mkdir(mode=0o700)
print(json.dumps(dict(synthetic=True, verified=True)))
""")
    subprocess.run([*args, "profile", "add", "work"], check=True, timeout=10, capture_output=True)
    profile = root / "profiles/work"
    runtime = profile / "claude"
    marker = profile / "profile.json"
    launch = root / "launch"
    launch.touch()

    def login(ok=False, runs=False):
        before = launch.read_text()
        result = subprocess.run([*args, "profile", "login", "work", "claude"],
                                capture_output=True, env=env, timeout=12)
        assert (result.returncode == 0) == ok
        assert launch.read_text() == before + ("login\n" if runs else "")
        if ok:
            assert json.loads(result.stdout)["signed_in"]

    login(True, True)
    for folder in (profile, runtime, profile.parent):
        folder.chmod(0o755)
        login()
        folder.chmod(0o700)
    marker.chmod(0o644)
    login()
    marker.chmod(0o600)
    os.link(marker, root / "alias")
    login()
    (root / "alias").unlink()
    original = marker.read_text()
    marker.write_text(json.dumps(dict(name="other", share_operator=False)))
    login()
    marker.write_text(original)
    for path in (runtime, profile):
        path.rename(root / "moved")
        path.symlink_to(root / "moved", target_is_directory=True)
        login()
        path.unlink()
        (root / "moved").rename(path)
    (root / "replace").touch()
    login(False, True)
    (root / "replace").unlink()
    login(True, True)

    def managed(update, expected):
        hub.states, hub.update = [], update
        before = launch.read_text()
        worker = subprocess.Popen([*args, "run"], env=env, stdout=subprocess.DEVNULL)
        try:
            end = time.monotonic() + 15
            while len(hub.states) < 2:
                assert worker.poll() is None and time.monotonic() < end, hub.states
                time.sleep(.02)
        finally:
            worker.terminate()
            worker.wait(timeout=10)
        assert worker.returncode == 0 and hub.states == ["finishing", expected]
        assert launch.read_text() == before + "switch\n"

    def change(**values):
        config.write_text(json.dumps(dict(json.loads(config.read_text()), **values)))

    def replace_marker():
        marker.rename(profile / "before")
        marker.write_text(original)
        marker.chmod(0o600)

    managed(lambda: change(unrelated=True), "signed_in")
    managed(replace_marker, "failed")
    managed(lambda: change(operator="different"), "failed")
    # A result has reached the runner but the child has not exited.
    # A switch before that exit invalidates the report and requests a
    # new one straight away, without waiting for the minute cache.
    change(runtimes=dict(claude=dict(probe="local", installed=True)))
    (root / "fake/tool.py").write_text("""
import json
print(json.dumps(dict(synthetic=True, authenticated="missing", installed=True)))
""")
    hub.states, hub.update, hub.reports, hub.start = [], lambda: None, [], root / "started"
    before = launch.read_text()
    worker = subprocess.Popen([*args, "run"], env=env, stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 15
        while "new@example.test" not in json.dumps(hub.reports) or len(hub.states) < 2:
            assert worker.poll() is None and time.monotonic() < end, hub.states
            time.sleep(.03)
        assert hub.states == ["finishing", "signed_in"]
        assert "old@example.test" not in json.dumps(hub.reports)
        assert launch.read_text() == before + "status\nswitch\nstatus\n"
        rows = {p["name"]: p["runtimes"] for p in hub.reports[-1]}
        assert rows["work"]["claude"]["signed_in"]
        assert rows["work"]["claude"]["account"]["email"] == "new@example.test"
    finally:
        worker.terminate()
        assert worker.wait(timeout=10) == 0
    assert not (root / "outside").exists()


with tempfile.TemporaryDirectory(prefix="runner-rattle-profile-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(tmp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Named synthetic CLI and switch checked home, inherited config, registration and replacement")
