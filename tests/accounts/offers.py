"""Observe the account offers and the corresponding actions on one managed runner."""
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
offers = ["model_sign_out_v1", "model_remove_v1", "model_connect_v1",
          "claude_login_v1", "plan_usage_v1"]
logins = [dict(id="link", kind="connect", runtime="codex", synthetic=True),
          dict(id="drop", kind="remove", runtime="codex", profile="temporary", synthetic=True),
          dict(id="off", kind="sign_out", runtime="pi", synthetic=True)]
plan = dict(id="read", runtime="claude", subscription="held", synthetic=True)
usage = dict(id="usage", provider="claude", subscription="held", synthetic=True)


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            self.reply([])
        elif self.path.endswith("/runner-logins"):
            self.reply(dict(logins=logins))
        elif self.path.endswith("/runner-subscription-refreshes"):
            self.reply(dict(refreshes=[plan]))
        else:
            self.reply({})

    def do_POST(self):
        hub = self.server
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            hub.beats.append(row)
            self.reply(dict(subscription_accounts=True, runtime_credential_source=True))
        elif self.path.endswith("/runner-claude-logins"):
            hub.live.append(row)
            self.reply(dict(usage=[usage]))
        elif self.path.endswith("/runner-claude-logins/held/usage"):
            hub.usage.append(row)
            self.reply({})
        elif self.path.endswith("/runner-subscription-refreshes/read/report"):
            hub.plans.append(row)
            self.reply({})
        elif "/runner-logins/" in self.path and self.path.endswith("/report"):
            key = self.path.split("/")[-2]
            hub.reports[key].append(row)
            if (key, row["state"]) in (("link", "waiting"), ("drop", "finishing")):
                (hub.root / key).touch()
            self.reply(dict(state=row["state"]))
        else:
            self.reply({})


def exercise(root, hub):
    hub.root = root
    hub.beats, hub.usage, hub.live, hub.plans = [], [], [], []
    hub.reports = {job["id"]: [] for job in logins}
    key = dict(source="computer", name="DEMO_API_KEY")
    profile = dict(authenticated="ready", synthetic=True,
                   account=dict(type="chatgpt", email="profile@example.test"))
    codex = dict(installed=True, synthetic=True, authenticated="ready", key=key,
                 account=dict(type="chatgpt", email="first@example.test", planType="Demo"),
                 profiles=dict(temporary=dict(authenticated="ready"), readable=profile))
    ready = dict(installed=True, authenticated="ready")
    config = dict(runner_id="sim", synthetic_accounts=True, fixture_epoch_s=1704067200,
                  url=f"http://127.0.0.1:{hub.server_port}",
                  runtimes=dict(codex=codex, pi=ready, claude=ready))
    (root / "runner.json").write_text(json.dumps(config))
    (root / "fake").mkdir()
    (root / "fake/login.py").write_text("""
from pathlib import Path
import json, sys, time
kind, runtime, profile = sys.argv[1:]
out = dict(synthetic=True, verified=True)
if kind == "connect":
    assert runtime == "codex" and not profile
    print(json.dumps(dict(synthetic=True, phase="waiting")), flush=True)
    end = time.monotonic() + 8
    while not Path("link").exists():
        assert time.monotonic() < end
        time.sleep(.02)
    out["account"] = dict(type="chatgpt", email="second@example.test")
elif kind == "remove":
    assert runtime == "codex" and profile == "temporary" and Path("drop").exists()
elif kind == "sign_out":
    assert runtime == "pi" and not profile
elif kind == "refresh":
    assert runtime == "claude" and not profile
    info = dict(rateLimitType="seven_day", utilization=.37, resetsAt=1704153600)
    out["events"] = [dict(type="rate_limit_event", rate_limit_info=info)]
else:
    assert (kind, runtime, profile) == ("usage", "claude", "")
    out["seven_day"] = dict(utilization=42, resets_at="2024-01-02T00:00:00Z")
    out["five_hour"] = dict(utilization=15, resets_at="2024-01-01T01:00:00Z")
print(json.dumps(out))
""")
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 20
        while True:
            if (hub.plans and hub.usage and len(hub.beats) >= 2 and
                    all(rows and rows[-1]["state"] in ("done", "signed_out") for rows in hub.reports.values())):
                beat = hub.beats[-1]
                if ([p["name"] for p in beat["profiles"]] == ["readable"] and
                        beat["readiness"]["runtimes"]["pi"]["authenticated"] == "missing"):
                    break
            assert worker.poll() is None and time.monotonic() < end, "managed account actions did not finish"
            time.sleep(.03)
    finally:
        worker.terminate()
        worker.wait(timeout=10)
    assert worker.returncode == 0
    assert all([cap for cap in b["capabilities"] if cap in offers] == offers for b in hub.beats)
    first = hub.beats[0]
    assert sorted(p["name"] for p in first["profiles"]) == ["readable", "temporary"]
    assert all("account" not in p["runtimes"]["codex"] for p in first["profiles"])
    assert "account" not in first["readiness"]["runtimes"]["codex"]
    final = hub.beats[-1]
    own = final["readiness"]["runtimes"]["codex"]
    assert own["account"] == dict(kind="subscription", email="first@example.test", plan="Demo")
    assert own["key"] == key
    assert final["profiles"][0]["runtimes"]["codex"] == dict(
        signed_in=True, account=dict(kind="subscription", email="profile@example.test"))
    assert "second@example.test" not in json.dumps([hub.beats, hub.reports])
    assert json.loads((root / "state-sim/_signed_out.json").read_text()) == ["pi"]
    assert {k: [r["state"] for r in rows] for k, rows in hub.reports.items()} == dict(
        link=["waiting", "done"], drop=["finishing", "done"], off=["signed_out"])
    assert all((r["url"], r["code"], r["lines"]) == ("", "", []) for rows in hub.reports.values() for r in rows)
    assert hub.live[0] == dict(live=[])
    assert len(hub.usage) == 1
    used = hub.usage[0]
    assert (used["id"], used["state"]) == ("usage", "succeeded")
    assert used["seven_day"]["used_percent"] == 42 and used["five_hour"]["used_percent"] == 15
    assert hub.plans == [dict(state="succeeded", runtime="claude", subscription="held", profile="",
                              plan=dict(used_percent=37, resets_at="2024-01-02T00:00:00+00:00"))]


with tempfile.TemporaryDirectory(prefix="runner-rattle-offers-", dir="/tmp") as temp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(temp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Managed account offers exercised synthetic connect, removal, sign-out, usage and plan reads")
