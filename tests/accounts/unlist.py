"""Retire only the confirmed synthetic profile on the matching registration."""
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
remove = dict(id="drop", kind="remove", runtime="codex", profile="guest", synthetic=True)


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
            self.reply([])
        elif self.path.endswith("/runner-logins"):
            self.reply(dict(logins=self.server.logins))
        else:
            self.reply({})

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            assert "fixture.json" not in json.dumps(body)
            hub.beats.append({p["name"]: p["runtimes"] for p in body["profiles"]})
        elif self.path.endswith("/runner-logins/drop/report"):
            state = body["state"]
            if state == "finishing":
                config = json.loads(hub.path.read_text())
                hub.update(config)
                hub.path.write_text(json.dumps(config))
                hub.confirmed = config
            hub.reports.append(state)
            return self.reply(dict(state=state))
        self.reply({})


def exercise(root, hub):
    args = [sys.executable, supervisor, "--root", root, "--binary", binary]
    (root / "fake").mkdir()
    (root / "fake/login.py").write_text("""
import json, sys
assert sys.argv[1:] == ["remove", "codex", "guest"]
print(json.dumps(dict(synthetic=True, verified=True)))
""")
    (root / "runner.json").write_text("{}")
    hub.path = root / "fixture.json"
    profiles = {name: dict(dir=f"profiles/{name}", generation=1) for name in ("guest", "home")}

    def fresh(sibling="missing"):
        ready = dict(installed=True, authenticated="ready")
        codex = dict(ready, profiles=dict(guest=dict(authenticated="ready")))
        claude = dict(ready, profiles=dict(guest=dict(authenticated=sibling)))
        cfg = dict(runner_id="sim", synthetic_accounts=True, operator="first", profiles=profiles,
                   bot_profiles=dict(one="guest", two="home"), default_profile="home",
                   runtimes=dict(codex=codex, claude=claude), url=f"http://127.0.0.1:{hub.server_port}")
        hub.path.write_text(json.dumps(cfg))

    def run(update=None, expected=None):
        hub.beats, hub.reports = [], []
        hub.logins, hub.update = ([remove] if update else []), update
        worker = subprocess.Popen([*args, "--config=fixture.json", "run"], stdout=subprocess.DEVNULL)
        try:
            end = time.monotonic() + 15
            while not hub.beats or (update and len(hub.reports) < 2):
                assert worker.poll() is None and time.monotonic() < end, "missing removal report"
                time.sleep(.03)
        finally:
            worker.terminate()
            worker.wait(timeout=10)
        assert worker.returncode == 0
        assert hub.reports == (["finishing", expected] if update else [])
        assert (root / "runner.json").read_text() == "{}"
        return json.loads(hub.path.read_text())

    fresh()
    saved = run(lambda c: c.update(unrelated=True), "done")
    assert saved["unrelated"] and saved["profiles"] == {"home": profiles["home"]}
    assert saved["bot_profiles"] == {"two": "home"}
    assert all("guest" not in rt["profiles"] for rt in saved["runtimes"].values())
    assert hub.path.stat().st_mode & 0o777 == 0o600
    run()
    assert set(hub.beats[0]) == {"home"}
    subprocess.run([*args, "--config", "fixture.json", "profile", "add", "guest"],
                   stdout=subprocess.DEVNULL, timeout=10, check=True)
    run()
    assert not hub.beats[0]["guest"]["codex"]["signed_in"]

    # The fixture directory is never deleted. A sibling known to be
    # signed in keeps the profile and bot binding over a restart.
    folder = root / "profiles" / "guest"
    fresh("ready")
    saved = run(lambda c: None, "done")
    assert saved["profiles"] == profiles and saved["bot_profiles"]["one"] == "guest"
    run()
    guest = hub.beats[0]["guest"]
    assert not guest["codex"]["signed_in"] and guest["claude"]["signed_in"]
    for mutation in [lambda c: c.update(default_profile="guest"),
                     lambda c: c.update(operator="second"),
                     lambda c: c.update(runner_id="changed"),
                     lambda c: c["profiles"]["guest"].update(generation=2),
                     lambda c: c["profiles"]["guest"].update(share_operator=True),
                     lambda c: c["runtimes"]["claude"]["profiles"]["guest"].update(authenticated="ready")]:
        fresh()
        saved = run(mutation, "failed")
        assert saved == hub.confirmed and (folder / "profile.json").is_file()


with tempfile.TemporaryDirectory(prefix="runner-rattle-unlist-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(tmp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Confirmed synthetic removals survived restart and preserved changed registrations and sibling profiles")
