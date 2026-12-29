"""Isolated fixture metadata reads run beside the named profile report."""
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


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        buf = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(buf)))
        self.end_headers()
        self.wfile.write(buf)

    def do_GET(self):
        if self.path.endswith("/runner-logins"):
            logins = []
            if self.server.ready.is_set() and self.server.held.exists() and not self.server.signed_out:
                logins.append(dict(id="leave", profile="gamma", runtime="codex", kind="sign_out", synthetic=True))
            return self.reply(dict(logins=logins))
        self.reply([] if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runner-logins/leave/report"):
            hub.signed_out = body["state"]
            return self.reply({})
        if self.path.endswith("/runners/heartbeat"):
            rows = {p["name"]: p["runtimes"]["codex"] for p in body.get("profiles", [])}
            hub.reports.append(rows)
            if ("weekly" in rows.get("alpha", {}) and "account" in rows.get("beta", {})
                    and rows.get("gamma", {}).get("signed_in")):
                hub.ready.set()
            return self.reply(dict(subscription_accounts=True, subscription_usage_sources=True))
        self.reply({})


child = """
import json, os, sys, time
from pathlib import Path
op, kind, name = sys.argv[1:]
root = Path(__file__).resolve().parents[1]
assert kind == "codex" and name in {"alpha", "beta", "gamma"}
assert Path.cwd() == root / "profiles" / name

def reply(**fields):
    print(json.dumps(dict(synthetic=True, ignored="omit-detail", **fields)), flush=True)

def receive(ident, method):
    row = json.loads(sys.stdin.readline())
    assert row["id"] == ident and row["method"] == method
    with Path("ops").open("a") as f:
        print(method, file=f)
    return row["params"]

if op == "sign_out":
    assert name == "gamma"
    Path("out").touch()
    reply(verified=True)
    sys.exit()
assert Path(os.environ["CODEX_HOME"]) == Path.cwd() / "codex"
if op == "status":
    if Path("out").exists():
        Path("seen-out").touch()
    reply(signed_in=not Path("out").exists())
    sys.exit()
assert op == "read"
receive(1, "initialize")
reply(id=1, result={})
assert receive(2, "account/read") == {"refreshToken": False}
if name == "beta":
    reply(id=2, result=dict(account=dict(type="apiKey")))
else:
    account = dict(type="chatgpt", email=name + "@example.test", planType="Fixture")
    reply(id=2, result=dict(account=account))
    receive(3, "account/rateLimits/read")
    if name == "gamma":
        Path("held").touch()
        time.sleep(30)
    rate = dict(windowDurationMins=10080, usedPercent=25, resetsAt=1704153600)
    reply(id=3, result=dict(rateLimits=dict(primary=rate)))
assert sys.stdin.readline() == ""
Path("closed").touch()
"""


def exercise(root, hub):
    cmd = [sys.executable, supervisor, "--root", root, "--binary", binary]
    (root / "runner.json").write_text(json.dumps(dict(
        runner_id="named", url=f"http://127.0.0.1:{hub.server_port}",
        synthetic_accounts=True, fixture_epoch_s=1_704_067_200,
        runtimes=dict(codex=dict(probe="local", installed=True)))))
    (root / "fake").mkdir()
    (root / "fake/login.py").write_text(child)
    (root / "fake/tool.py").write_text("""
import json
print(json.dumps(dict(synthetic=True, authenticated="missing", installed=True)))
""")
    for name in ["alpha", "gamma", "beta"]:
        subprocess.run([*cmd, "profile", "add", name], timeout=10, capture_output=True, check=True)
    hub.held = root / "profiles/gamma/held"
    hub.signed_out, hub.reports, hub.ready = "", [], threading.Event()
    worker = subprocess.Popen([*cmd, "run"], stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 17
        while (not hub.signed_out or not hub.held.with_name("seen-out").exists() or not hub.reports or
               hub.reports[-1].get("gamma", {}).get("signed_in") is not False):
            assert worker.poll() is None and time.monotonic() < end, "named sign-out did not settle"
            time.sleep(.03)
        assert hub.signed_out == "signed_out"
        final = hub.reports[-1]
        assert list(final) == ["alpha", "beta", "gamma"]
        assert final["alpha"]["account"]["email"] == "alpha@example.test"
        assert final["alpha"]["weekly"]["used_percent"] == 25
        assert final["beta"]["account"]["kind"] == "api_key" and "weekly" not in final["beta"]
        assert "account" not in final["gamma"]
        reports = json.dumps(hub.reports)
        assert "omit-detail" not in reports and "gamma@example.test" not in reports
        for name in final:
            folder = root / "profiles" / name
            operations = ["initialize", "account/read"]
            if name != "beta":
                operations.append("account/rateLimits/read")
            assert (folder / "ops").read_text().splitlines() == operations
            assert (folder / "closed").exists() == (name != "gamma")
    finally:
        worker.terminate()
        assert worker.wait(timeout=10) == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-named-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(tmp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Named synthetic Codex probes preserved the scope, read only plan usage and dropped stale answers")
