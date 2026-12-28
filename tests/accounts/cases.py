"""No account, provider, login home or model subscription outside the fixture."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import uuid

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
epoch = 1_704_067_200
account = dict(verified=True, synthetic=True, account=dict(
    type="chatgpt", email="fixture@example.test", planType="Test Pro", ignored="omit-this"))
week = dict(windowDurationMins=10080, usedPercent=90.5, resetsAt=epoch + 86400)
usage = dict(verified=True, synthetic=True, rateLimits=dict(
    primary=week, secondary=dict(week, windowDurationMins=300, usedPercent=100)))
config = dict(synthetic_accounts=True, fixture_epoch_s=epoch,
              runtimes=dict(codex=dict(installed=True, profiles=dict(
                  demo=dict(authenticated="missing"), other=dict(authenticated="ready")))))
login = dict(synthetic=True, runtime="codex", profile="demo", id="fixture", kind="switch")
tick = {"op": "tick"}


def run(*events):
    text = json.dumps(dict(config=config, events=events)) + "\n"
    proc = subprocess.run([binary, "--accounts"], input=text, text=True, capture_output=True,
                          timeout=12, check=True)
    assert "omit-this" not in proc.stdout
    return json.loads(proc.stdout)["states"]


def answer(tag, data, status=200, child="svc-auth-poll"):
    return dict(op="answer", id=child, tag=tag, body=data, status=status)


def identity():
    rows = run(dict(account, op="account", runtime="codex"),
               dict(op="account", runtime="claude", synthetic=True, loggedIn=True,
                    authMethod="api-key", email="fixture@example.invalid", subscriptionType="Team",
                    orgName="x" * 48),
               dict(op="account", runtime="claude", synthetic=True, loggedIn=False),
               dict(usage, op="weekly"),
               dict(usage, op="weekly", rateLimits=dict(primary=week, secondary=week)),
               dict(usage, op="weekly", rateLimits=dict(primary=dict(week, usedPercent=101))))
    account_row, other, absent, limits, ambiguous, failed = (row["actions"][0] for row in rows)
    assert account_row == dict(kind="subscription", email="fixture@example.test", plan="Test Pro")
    assert other == dict(kind="api_key", email="fixture@example.invalid", plan="Team")
    assert absent is None
    assert limits["weekly"]["resets_at"] == "2024-01-02T00:00:00+00:00"
    assert limits["five_hour"]["status"] == "rejected"
    assert ambiguous["state"] == "unavailable" and failed["state"] == "failed"


def session():
    child = "svc-auth-1"
    opening = [tick, answer("logins", dict(logins=[login])), tick]
    finish = [dict(op="in", id=child, line=json.dumps(account)), dict(op="exit", id=child, code=0), tick]
    ready = [*opening, *finish]
    rows = run(*ready, answer("result", dict(state="finishing"), child=child), tick,
               answer("result", {}, 503, child), dict(tick, at_ms=1999), dict(tick, at_ms=2000))
    assert rows[2]["actions"][0]["args"] == ["switch", "codex", "demo"]
    assert rows[5]["actions"][0]["body"]["state"] == "finishing"
    assert not rows[5]["profiles"][0]["runtimes"]["codex"]["signed_in"]
    assert rows[7]["profiles"][0]["runtimes"]["codex"]["signed_in"]
    assert rows[7]["actions"][0]["body"]["state"] == "done"
    assert not rows[9]["actions"] and rows[10]["actions"][-1] == rows[7]["actions"][0]
    denied = run(*ready, answer("result", dict(state="cancelled"), child=child), tick)
    assert not denied[-1]["profiles"][0]["runtimes"]["codex"]["signed_in"]
    cancel = run(*opening, answer("logins", dict(logins=[])), tick)
    assert cancel[-1]["actions"][0]["signal"] == "KILL"
    failure = run(*opening, dict(op="exit", id=child, code=0), tick)
    assert failure[-1]["actions"][0]["body"]["state"] == "failed"
    limited = run(tick, answer("refresh", dict(refreshes=[login])), tick, dict(tick, at_ms=15_000))
    assert any(a.get("signal") == "KILL" for a in limited[-1]["actions"])
    remove = dict(login, kind="remove", profile="other")
    rows = run(tick, answer("logins", dict(logins=[remove])), tick, *finish,
               answer("result", dict(state="finishing"), child=child), tick)
    assert [p["name"] for p in rows[5]["profiles"]] == ["demo", "other"]
    assert [p["name"] for p in rows[7]["profiles"]] == ["demo"]


def plans():
    spec = dict(synthetic=True, runtime="codex", kind="codex_login", id="fixture", revision=4)
    first = dict(op="start", id="a", synthetic_subscription=spec)
    second = dict(first, id="b")
    states = run(first, second, dict(op="rotate", id="fixture", revision=5),
                 dict(op="rotate", id="fixture", revision=3), dict(first, id="stale"),
                 dict(op="end", id="a"), dict(op="end", id="b", park=True),
                 dict(tick, at_ms=119999), dict(tick, at_ms=120000),
                 dict(first, synthetic_subscription=dict(spec, runtime="claude", kind="claude_token")))
    assert states[0]["actions"][0]["binding"] == ":subscription:fixture"
    assert len(states[1]["live"]) == 1 and states[2]["actions"] == [True]
    assert states[3]["actions"] == [False] and not states[4]["actions"][0]["ok"]
    assert states[7]["live"] == [dict(subscription="fixture", revision=5)]
    assert not states[8]["live"] and states[9]["actions"][0]["binding"] == ":subscriptions"
    child = "svc-auth-1"
    states = run(tick, answer("logins", dict(logins=[dict(login, kind="sign_in")])), tick,
                 dict(op="forget", profile="demo", runtime="codex"),
                 dict(op="in", id=child, line=json.dumps(account)), dict(op="exit", id=child, code=0), tick)
    assert states[-1]["actions"][0]["body"]["state"] == "failed"
    assert not states[-1]["profiles"][0]["runtimes"]["codex"]["signed_in"]


def stale_reads():
    # A usage read sees the old account. The new sign-in must invalidate it.
    start = [tick, answer("refresh", dict(refreshes=[login])), tick,
             answer("logins", dict(logins=[dict(login, id="new", kind="sign_in")])), tick]
    states = run(*start,
                 dict(op="in", id="svc-auth-2", line=json.dumps(account)),
                 dict(op="exit", id="svc-auth-2", code=0), tick,
                 dict(op="in", id="svc-auth-1", line=json.dumps(usage)),
                 dict(op="exit", id="svc-auth-1", code=0), tick)
    current = states[-1]["profiles"][0]["runtimes"]["codex"]
    assert current["signed_in"] and current["account"]["email"] == "fixture@example.test"
    assert states[-1]["actions"][0]["body"]["state"] == "failed" and "weekly" not in current
    first = dict(login, id="first", kind="sign_in")
    other = dict(login, id="other", profile="other", kind="sign_out")
    states = run(tick, answer("logins", dict(logins=[first, other])), tick,
                 dict(op="in", id="svc-auth-2", line=json.dumps(account)),
                 dict(op="in", id="svc-auth-1", line=json.dumps(account)),
                 dict(op="exit", id="svc-auth-1", code=0), dict(op="exit", id="svc-auth-2", code=0), tick,
                 dict(op="forget", runtime="codex", profile="demo"))
    assert [p["runtimes"]["codex"]["signed_in"] for p in states[-2]["profiles"]] == [True, False]
    assert "account" not in states[-1]["profiles"][0]["runtimes"]["codex"]


def refusals():
    common = dict(op="check", runtime="pi", bot="first", grant_revision=1,
                  available=dict(computer=True, terminal=True, shared=True))
    cases = run(common, dict(common, op="reject"), common, dict(common, bot="second"),
                dict(common, grant_revision=2), dict(common, op="reject", bot=""),
                dict(common, bot="second"), dict(common, at_ms=300000),
                dict(common, signed_out=True), dict(common, available=dict(terminal=True, shared=True)),
                dict(common, available=dict(shared=True)))
    results = [row["actions"][0] for row in cases]
    assert results[0]["source"] == "computer"
    assert results[2]["rejected"] and not results[3]["rejected"] and not results[4]["rejected"]
    assert results[6]["rejected"] and not results[7]["rejected"] and "source" not in results[8]
    assert results[9]["source"] == "terminal" and results[10]["source"] == "shared"


done = threading.Event()
completed = threading.Event()
released = threading.Event()
frames = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.server.headers_seen.append((self.command, self.path, self.headers))
        if self.path.endswith("/runner-logins"):
            self.reply({"logins": [login]})
        elif self.path.endswith("/runner-subscription-refreshes"):
            self.reply({"refreshes": [dict(login, id="read", profile="other")]})
        else:
            self.reply([])

    def do_POST(self):
        self.server.headers_seen.append((self.command, self.path, self.headers))
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        frames.append((self.path, data))
        if self.path.endswith("/runners/enroll"):
            if data["label"] == "invalid":
                self.reply(dict(error=dict(detail="body.label: Extra input")), 422)
            elif data["label"] == "legacy" and "device_id" in data:
                self.reply(dict(error=dict(detail="body.device_id: Extra input")), 422)
            else:
                self.reply(dict(runner_id="registration", token="synthetic", synthetic_accounts=True))
        elif self.path.endswith("/jobs/claim"):
            if self.server.claimed:
                self.reply({})
            else:
                self.server.claimed = True
                spec = dict(synthetic=True, id="owned", revision=3, kind="claude_login", runtime="claude")
                self.reply(dict(attempt=dict(id="holder", bot="fixture", config=dict(runtime="claude"),
                                             lease_seconds=60, prompt="demo", synthetic_subscription=spec)))
        elif self.path.endswith("/attempts/holder/events"):
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/attempts/holder/complete"):
            self.reply({})
            completed.set()
        elif self.path.endswith("/runner-logins/fixture/report"):
            self.reply({"state": data["state"]})
        elif self.path.endswith("/runner-claude-logins"):
            shown = data.get("live", [])
            self.server.observed.append(shown)
            if shown == [dict(subscription="owned", revision=4)]:
                self.server.release.touch()
            if not shown and self.server.release.exists():
                released.set()
            self.reply(dict(usage=[dict(id="usage", subscription="plan", provider="codex", synthetic=True)],
                            revisions=[dict(subscription="owned", revision=4, synthetic=True)] if shown else []))
        else:
            self.reply({})
        if self.path.endswith("/runners/heartbeat"):
            if any(row["name"] == "demo" and row["runtimes"]["codex"]["signed_in"]
                   for row in data.get("profiles", [])):
                done.set()


def registration(root, cmd, url):
    (root / "fixture.json").write_text(json.dumps(dict(code="synthetic", synthetic_device_id=True)))

    def call(name, *args, ok=True):
        result = subprocess.run([*cmd, "--config", name + ".json", *args], timeout=10,
                                capture_output=True, text=True)
        assert (result.returncode == 0) == ok
        if ok:
            return json.loads(result.stdout)

    for label in ["invalid", "legacy", "modern"]:
        args = ("enroll", "--code-file", "fixture.json", "--label", label, "--projects", "bots",
                "--environment", "test", "--url", url)
        call(label, *args, ok=label != "invalid")
        path = root / (label + ".json")
        if label == "invalid":
            assert not path.exists()
            continue
        row = json.loads(path.read_text())
        assert row.get("device_id") == ("ab" * 32 if label == "modern" else None)
        assert row["environment"] == "test" and path.stat().st_mode & 0o777 == 0o600
        call(label, *args, ok=False)
    assert [(b["label"], "device_id" in b) for path, b in frames if path.endswith("/enroll")] == [
        ("invalid", True), ("legacy", True), ("legacy", False), ("modern", True)]
    for name in ["a--b", "UP", "-bad", "x" * 81, "bad.", "a_b"]:
        call("modern", "profile", "add", name, ok=False)
    assert call("modern", "profile", "add", "--share-operator", "dev-1")["share_operator"]
    call("modern", "profile", "login", "dev-1", "codex", ok=False)
    assert call("modern", "profile", "add", "dev-2")["default_profile"] == "dev-1"
    assert call("modern", "profile", "list")["profiles"]["dev-2"]["dir"] == "profiles/dev-2"
    folder = root / "profiles" / "dev-2"
    assert json.loads((folder / "profile.json").read_text()) == dict(name="dev-2", share_operator=False)
    assert (folder / "claude").stat().st_mode & 0o777 == 0o700
    (folder.parent / "link").symlink_to(folder, target_is_directory=True)
    call("modern", "profile", "add", "link", ok=False)


def headers(records):
    keys = set()
    assert {method for method, _, _ in records} == {"GET", "POST"}
    for method, path, fields in records:
        assert fields["User-Agent"] == "Tico-Client/0.2.1" and fields["Accept"] == "application/json"
        assert fields["Authorization"] == "Bearer synthetic"
        if method == "GET":
            assert "Idempotency-Key" not in fields and "Content-Type" not in fields
        else:
            assert fields["Idempotency-Key"] and fields["Content-Type"] == "application/json"
            if path.endswith("/runners/enroll"):
                key = uuid.UUID(fields["Idempotency-Key"])
                assert key.version == 4 and key not in keys
                keys.add(key)
    assert len(keys) == 4


def exercise(root):
    (root / "fake").mkdir()
    (root / "profiles" / "demo").mkdir(parents=True)
    (root / "fake" / "login.py").write_text(
        "import sys, json\n"
        "assert len(sys.argv) == 4 and sys.argv[2] == 'codex'\n"
        f"print(json.dumps({usage!r} if sys.argv[1] in ('usage', 'refresh') else {account!r}))\n")
    (root / "fake" / "claude.py").write_text("""
import json, sys, time
from pathlib import Path
for line in sys.stdin:
    end = time.monotonic() + 10
    while not Path(__file__).with_name('release').exists():
        assert time.monotonic() < end
        time.sleep(0.02)
    print(json.dumps(dict(type='result', result='finished', is_error=False)), flush=True)
    break
""")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.claimed = False
        hub.headers_seen = []
        hub.release = root / "fake" / "release"
        hub.observed = []
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        settings = dict(config, runner_id="sim", projects_dir="bots", url=f"http://127.0.0.1:{hub.server_port}",
                        profiles=dict(demo=dict(dir="profiles/demo")), default_profile="demo")
        (root / "runner.json").write_text(json.dumps(settings))
        cmd = [sys.executable, supervisor, "--root", root, "--binary", binary]
        registration(root, cmd, settings["url"])
        output = subprocess.run([*cmd, "profile", "login", "demo", "codex"], text=True,
                                capture_output=True, timeout=12, check=True)
        assert json.loads(output.stdout)["signed_in"] and "omit-this" not in output.stdout
        runner = subprocess.Popen([*cmd, "run"], stdout=subprocess.DEVNULL)
        try:
            assert done.wait(10)
            assert completed.wait(12) and released.wait(5)
            assert [row[0]["revision"] for row in hub.observed if row] == [3, 4]
            end = time.monotonic() + 5
            while time.monotonic() < end:
                reports = [data for path, data in frames if path.endswith("/report") or path.endswith("/usage")]
                if len(reports) >= 4:
                    break
                time.sleep(0.05)
            assert [r["state"] for r in reports if "lines" in r] == ["finishing", "done"]
            assert any(r.get("weekly", {}).get("used_percent") == 90.5 for r in reports)
            assert any(r.get("seven_day", {}).get("used_percent") == 90.5 for r in reports)
            assert "omit-this" not in json.dumps(frames)
        finally:
            runner.terminate()
            runner.wait(timeout=10)
            hub.shutdown()
            thread.join(timeout=5)
        assert runner.returncode == 0
        headers(hub.headers_seen)


identity()
session()
plans()
stale_reads()
refusals()
with tempfile.TemporaryDirectory(prefix="runner-rattle-accounts-", dir="/tmp") as tmp:
    exercise(Path(tmp))
print("Account labels, weekly windows, switch confirmation, cancellation, CLI and loopback reports passed")
