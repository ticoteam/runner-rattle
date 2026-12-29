"""Synthetic plan delivery and fallback activation against one loopback hub."""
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
supervisor = Path(__file__).with_name("activation_host.py")
primary = dict(synthetic=True, runtime="codex", id="blue")
candidate = dict(synthetic=True, runtime="claude", id="green")
direct = dict(primary, kind="codex_login", revision=2)
next_plan = dict(candidate, kind="claude_login", revision=4)
offers = ["model_subscriptions_v1", "model_subscription_activation_v1", "plan_switch_resume_v1"]
invalid_claims = ("off", "invalid", "unlisted", "partial", "object", "wrong-runtime")
live = {row["runtime"]: dict(subscription=row["id"], revision=row["revision"])
        for row in [direct, next_plan]}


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
        hub = self.server
        if self.path.endswith("/runners/assignments"):
            return self.reply([])
        if self.path.endswith("/credential-runtime"):
            hub.fetch.append("direct")
            rows = [direct]
            if hub.case == "named":
                rows.append(next_plan)
            if hub.case == "stale":
                rows = [dict(direct, id="other")]
            if hub.case == "premature":
                rows.append(next_plan)
            return self.reply(dict(subscriptions=rows))
        if self.path.endswith("/credential-runtime?subscription_runtime=claude"):
            hub.fetch.append("activate")
            if hub.case != "held" and not (hub.root / "primary-exit").is_file():
                hub.early = True
            accepted = dict(subscriptions=[next_plan], subscription_activated=True)
            if hub.case == "rollback":
                accepted.pop("subscription_activated")
            elif hub.case == "mismatch":
                accepted["subscriptions"] = [dict(next_plan, id="wrong")]
            elif hub.case == "different":
                accepted["subscriptions"] = [dict(direct, id="green")]
            elif hub.case == "unmarked":
                accepted["subscriptions"] = [dict(next_plan, synthetic=False)]
            elif hub.case == "ambiguous":
                accepted["subscriptions"] = [next_plan, next_plan]
            elif hub.case == "both":
                accepted["subscriptions"] = [direct, next_plan]
            elif hub.case == "denied":
                return self.reply({}, 403)
            return self.reply(accepted)
        self.reply({})

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            hub.beats.append(data["capabilities"])
            if hub.case == "rejected" and len(hub.beats) == 1 and offers[1] in hub.beats[0]:
                index = hub.beats[0].index(offers[1])
                return self.reply(dict(error=dict(detail=f"body.capabilities.{index}: unknown")), 422)
        elif self.path.endswith("/jobs/claim") and not hub.sent:
            hub.sent = True
            return self.reply(dict(attempt=hub.attempt))
        elif self.path.endswith("/events"):
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/runner-claude-logins"):
            hub.released = bool(hub.live and not data["live"])
            if data["live"]:
                hub.live.append(data["live"])
            for kind, expected in live.items():
                if data["live"] == [expected]:
                    (hub.root / kind).touch()
        elif self.path.endswith("/complete"):
            hub.done = data
        self.reply({})


child = """
from pathlib import Path
import json, sys, time
root = Path(__file__).resolve().parents[1]
kind = Path(__file__).stem
with (root / 'started').open('a') as trace:
    print(kind, file=trace)
end = time.monotonic() + 8
while not (root / kind).exists():
    assert time.monotonic() < end
    time.sleep(.02)

def emit(**row):
    print(json.dumps(row), flush=True)

def request():
    line = sys.stdin.readline()
    assert all(label not in line for label in ['blue', 'green'])
    return json.loads(line)

if kind == 'codex':
    emit(id=request()['id'], result={})
    assert request()['method'] == 'initialized'
    emit(id=request()['id'], result=dict(thread=dict(id='base')))
    emit(id=request()['id'], result=dict(turn=dict(id='turn')))
    emit(method='turn/started', params=dict(threadId='base', turn=dict(id='turn')))
    usage = dict(inputTokens=4, cachedInputTokens=1, outputTokens=1, totalTokens=5)
    emit(method='thread/tokenUsage/updated', params=dict(threadId='base', turnId='turn',
         tokenUsage=dict(last=usage, total=usage)))
    turn = dict(id='turn', status='completed')
    if not (root / 'succeed').exists():
        turn.update(status='failed', error=dict(message='Usage limit', codexErrorInfo='rateLimitExceeded'))
    emit(method='turn/completed', params=dict(threadId='base', turn=turn))
    sys.stdin.read()
    (root / 'finished').touch()
else:
    request()
    emit(type='result', result='ok', is_error=False)
"""


def exercise(root, hub, case):
    hub.root, hub.case = root, case
    hub.sent, hub.early, hub.released, hub.done = False, False, False, None
    hub.live, hub.fetch, hub.beats = [], [], []
    job = dict(id="demo", bot="demo", config=dict(runtime="codex", model="base"),
               lease_seconds=60, prompt="hello", subscriptions=[primary, dict(candidate, activate=True)],
               fallback_models=[dict(runtime="claude", model="other")])
    if case == "named":
        job["subscriptions"] = [primary, candidate]
        job["config"]["fallback"] = dict(harness="claude", model="other")
    if case == "held":
        job["config"]["primary_held"] = "2099-01-01T00:00:00Z"
        job["subscriptions"] = [dict(candidate, activate=True)]
    if case == "invalid":
        job["subscriptions"][1]["id"] = "../unused"
    if case == "unlisted":
        job["subscriptions"] = [dict(runtime="codex", id="blue")]
    if case == "partial":
        job["subscriptions"] = [primary, dict(candidate, synthetic=False)]
    if case == "wrong-runtime":
        job["subscriptions"][1]["runtime"] = "claude&other=unused"
    if case == "object":
        job["subscriptions"] = {"codex": "blue"}
    if case == "rejected":
        job["subscriptions"] = [primary]
        job.pop("fallback_models")
    if case in ("unused", "rejected"):
        (root / "succeed").touch()
    hub.attempt = job
    cfg = dict(runner_id="sim", url=f"http://127.0.0.1:{hub.server_port}",
               synthetic_accounts=True, synthetic_plans=case != "off")
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    for kind in live:
        (root / "fake" / f"{kind}.py").write_text(child)
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 16
        while not hub.done or (hub.live and not hub.released):
            assert worker.poll() is None and time.monotonic() < end, "missing plan lifecycle " + case
            time.sleep(.03)
    finally:
        worker.terminate()
        worker.wait(timeout=10)
    assert worker.returncode == 0, (case, "supervisor exit", worker.returncode)
    status = root / "primary-exit"
    how = status.read_text() if status.is_file() else "absent"
    eof = (root / "finished").exists()
    assert hub.beats, (case, "missing heartbeat")
    assert not hub.early, (case, "activation before primary exit", how, eof)
    if "activate" in hub.fetch and case != "held":
        assert how in ("ok", "signal"), (case, "primary shutdown", how)
        print("plan handoff", case, "primary exit", how, "observed EOF", eof, flush=True)
    assert [name for name in hub.beats[0] if name in offers] == ([] if case == "off" else offers), case
    if case == "rejected":
        assert len(hub.beats) >= 2
        assert hub.beats[1] == [name for name in hub.beats[0] if name != offers[1]]
        assert all(offers[0] in beat and offers[1] not in beat for beat in hub.beats[1:])
    started = (root / "started").read_text().splitlines() if (root / "started").exists() else []
    expected = [] if case in (*invalid_claims, "stale", "premature", "held") else ["codex"]
    if case in ("auto", "held", "named", "both"):
        expected.append("claude")
    assert started == expected, case
    assert hub.live == [[live[kind]] for kind in expected], case
    calls = [] if case in (*invalid_claims, "held") else ["direct"]
    if case not in (*invalid_claims, "stale", "premature", "unused", "named", "rejected"):
        calls.append("activate")
    assert hub.fetch == calls, case
    success = case in ("auto", "held", "named", "unused", "rejected", "both")
    assert hub.done["outcome"] == ("completed" if success else "failed"), case
    if case in ("auto", "named", "both"):
        assert hub.done["fallback"] == "claude", case
    if case in ("unused", "rejected"):
        assert hub.done["usage"]["billing"] == "subscription", case
    if not success and started:
        assert hub.done["limited"], case


with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for situation in ("auto", "unused", "named", "held", *invalid_claims, "rejected", "both", "stale", "premature",
                          "rollback", "denied", "mismatch", "different", "ambiguous", "unmarked"):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-activation-", dir="/tmp") as tmp:
                exercise(Path(tmp), server, situation)
    finally:
        server.shutdown()
        thread.join(timeout=5)
print("Synthetic plan offers, selective refusal and upfront, deferred and stale candidate paths validated")
