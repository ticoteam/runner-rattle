"""Negotiated usage provenance and scoped plan windows from a supervised turn."""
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
plan = dict(synthetic=True, id="demo", runtime="claude", kind="claude_login", revision=1)
job = dict(id="hold", bot="fixture", prompt="hello", lease_seconds=60,
           config=dict(runtime="claude"), synthetic_subscription=plan)
accepted = dict(subscription_accounts=True, subscription_usage_sources=True, subscription_usage_attempts=True,
                subscription_usage_models=True)
config = dict(runner_id="sim", synthetic_accounts=True, fixture_epoch_s=1760000000,
              runtimes=dict(claude=dict(installed=True, authenticated="missing"),
                            codex=dict(installed=True, authenticated="ready")))


def replay():
    own = dict(id="login-turn", config=dict(runtime="codex"), _billing=dict(codex="subscription"))
    full = dict(op="window", attempt=job, window_minutes=10080, used_percent=77)
    events = [
        dict(op="window", attempt=own, window_minutes=300, used_percent=12.5, plan_type="pro"),
        dict(op="window", attempt=own, window_minutes=300, used_percent=101),
        dict(op="window", attempt=dict(own, _billing={}), window_minutes=300, used_percent=25),
        full, dict(op="readiness"),
        dict(op="beat", subscription_usage_sources=True),
        dict(op="window", attempt=job, scope="model", used_percent=99),
        dict(op="readiness"), dict(op="beat", **accepted), dict(op="readiness"),
        dict(op="forget", runtime="codex"), dict(op="readiness"),
    ]
    body = json.dumps(dict(config=config, events=events))
    result = subprocess.run([binary, "--accounts"], text=True, input=body + "\n", capture_output=True,
                            check=True, timeout=10)
    initial, partial, complete, last = [state["readiness"]["runtimes"] for state in
                                      json.loads(result.stdout)["states"] if "readiness" in state]
    assert initial["codex"]["account"]["plan"] == "pro"
    assert initial["codex"]["five_hour"]["used_percent"] == 12.5
    assert "origin" not in initial["codex"]["five_hour"] and "weekly" not in initial["claude"]
    assert partial["codex"]["five_hour"]["origin"] == "login"
    assert partial["claude"]["weekly"]["subscription_id"] == "demo"
    assert "attempt_id" not in partial["claude"]["weekly"] and "model_weekly" not in partial["claude"]
    assert complete["claude"]["model_weekly"]["used_percent"] == 99
    assert complete["claude"]["weekly"]["attempt_id"] == "hold"
    assert "account" not in last["codex"] and "five_hour" not in last["codex"]

    # An old provider can still be running after a new login has taken over.
    previous = dict(own, _login_generation=dict(codex=dict(profile=0)))
    current = dict(own, _login_generation=dict(codex=dict(profile=1)))
    update = dict(op="window", attempt=previous, window_minutes=300, used_percent=90)
    events = [dict(op="replace", runtime="codex"), dict(update, attempt=current, used_percent=1),
              update, dict(op="readiness")]
    result = subprocess.run([binary, "--accounts"], text=True, capture_output=True, check=True, timeout=10,
                            input=json.dumps(dict(config=config, events=events)) + "\n")
    codex = json.loads(result.stdout)["states"][-1]["readiness"]["runtimes"]["codex"]
    assert codex["five_hour"]["used_percent"] == 1


def account_read():
    own = dict(id="own", config=dict(runtime="codex"), _billing=dict(codex="subscription"))
    turn = dict(op="window", attempt=own, window_minutes=10080, used_percent=37, plan_type="plus")

    def read(email, at_ms, generation=0):
        account = dict(type="chatgpt", email=email, planType="pro", extra="discarded")
        return dict(op="read", runtime="codex", at_ms=at_ms, generation=generation,
                    frame=dict(synthetic=True, account_read=dict(result=dict(account=account))))

    changes = [turn, read("one@example.test", 1000), dict(turn, plan_type="max"),
               read("one@example.test", 2000), read("two@example.test", 3000),
               dict(op="read", runtime="codex", generation=0), turn,
               dict(op="read", runtime="codex", generation=1, frame=dict(synthetic=True, account=dict(type="apiKey")))]
    events = [e for change in changes for e in [change, dict(op="readiness")]]
    result = subprocess.run([binary, "--accounts"], text=True, capture_output=True, timeout=10, check=True,
                            input=json.dumps(dict(config=config, events=events)) + "\n")
    assert "discarded" not in result.stdout
    rows = [s["readiness"]["runtimes"]["codex"] for s in json.loads(result.stdout)["states"][1::2]]
    assert rows[0]["account"] == dict(plan="plus", checked_at=None)
    assert rows[1]["account"]["checked_at"] == "2025-10-09T08:53:21+00:00"
    assert rows[2]["account"] == dict(rows[1]["account"], plan="max")
    assert all(r["weekly"]["used_percent"] == 37 for r in rows[:4])
    assert "weekly" not in rows[4] and rows[4]["account"]["email"] == "two@example.test"
    assert rows[4] == rows[5] and rows[6]["weekly"]["used_percent"] == 37
    assert rows[7]["account"]["kind"] == "api_key" and "weekly" not in rows[7]


def limited():
    first = "2025-10-09T09:53:20+00:00"
    last = "2025-10-09T12:53:20+00:00"
    attempt = dict(job, limit_resets_at=True)
    spent = dict(op="window", attempt=attempt, status="rejected", resets_at=last)
    check = dict(op="limit", attempt=attempt, completion=dict(limited=True))
    events = [
        dict(spent, scope="model"), check,
        dict(spent, window_minutes=300, resets_at=first), check,
        dict(spent, window_minutes=10080, used_percent=100, status="allowed"), check,
        dict(check, completion=dict(limited=True, limit_resets_at="provider")),
        dict(check, attempt=job),
        dict(check, attempt=dict(attempt, synthetic_subscription=dict(plan, id="other"))),
        dict(spent, window_minutes=10080, resets_at="2026-02-01T00:00:00Z"),
        dict(check, at_ms=3600001),
    ]
    rows = subprocess.run([binary, "--accounts"], text=True,
                          input=json.dumps(dict(config=config, events=events)) + "\n",
                          capture_output=True, check=True, timeout=10)
    resets = [r["actions"][0].get("limit_resets_at") for r in json.loads(rows.stdout)["states"] if r["actions"]]
    assert resets == [None, first, last, "provider", None, None, None]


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
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            row = data["readiness"]["runtimes"]["claude"]
            if "model_weekly" in row:
                hub.earlier = row
                self.reply(dict(error=dict(detail="body.readiness.runtimes.claude.model_weekly: Extra input")), 422)
                return
            if hub.earlier and "weekly" in row:
                hub.retried = row
            self.reply(accepted)
            return
        if self.path.endswith("/jobs/claim") and not hub.sent:
            hub.sent = True
            self.reply(dict(attempt=job))
            return
        if self.path.endswith("/events"):
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
            return
        if self.path.endswith("/complete"):
            hub.done = data["outcome"]
        self.reply({})


def exercise(root, hub):
    hub.sent, hub.earlier, hub.retried, hub.done = False, None, None, None
    (root / "runner.json").write_text(json.dumps(dict(config, url=f"http://127.0.0.1:{hub.server_port}")))
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text("""
import json, sys
for line in sys.stdin:
    info = dict(rateLimitType="seven_day_overage_included", utilization=.99999, status="allowed_warning",
                resetsAt=1760030000, unifiedWindows=dict(seven_day=dict(utilization=.17, resetsAt=1760030000),
                    five_hour=dict(status="allowed", resetsAt=1760010000)))
    print(json.dumps(dict(type="rate_limit_event",rate_limit_info=info)), flush=True)
    print(json.dumps(dict(type="result",result="finished",is_error=False)), flush=True)
    break
""")
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 15
        while not hub.done or not hub.retried:
            assert worker.poll() is None and time.monotonic() < end, "missing negotiated usage"
            time.sleep(.03)
        assert hub.done == "completed"
        assert hub.earlier["authenticated"] == "missing"
        assert hub.earlier["model_weekly"]["used_percent"] == 99.99
        assert hub.earlier["model_weekly"]["status"] == "allowed_warning"
        assert hub.earlier["weekly"]["used_percent"] == 17
        assert hub.earlier["five_hour"]["used_percent"] is None
        for field in ["weekly", "five_hour", "model_weekly"]:
            row = hub.earlier[field]
            assert (row["origin"], row["subscription_id"], row["attempt_id"]) == ("subscription", "demo", "hold")
        assert hub.retried == {k: v for k, v in hub.earlier.items() if k != "model_weekly"}
    finally:
        worker.terminate()
        worker.wait(timeout=10)
    assert worker.returncode == 0


replay()
account_read()
limited()
with tempfile.TemporaryDirectory(prefix="runner-rattle-usage-", dir="/tmp") as temp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(temp), server)
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Negotiated operator and plan windows preserved distinct usage and model scopes")
