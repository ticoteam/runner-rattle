"""Claim-selected synthetic payer. No provider values or external accounts."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
claude = dict(id="first", kind="claude_token", runtime="claude", synthetic=True)
codex = dict(id="second", kind="codex_login", runtime="codex", revision=2, synthetic=True)


def job(case):
    primary = codex if case in ("held", "limited") else claude
    if case == "apiopen":
        primary = dict(codex, kind="openai_key")
    if case == "apianthropic":
        primary = dict(claude, kind="anthropic_key")
    if case == "login":
        primary = dict(claude, kind="claude_login")
    if case in ("acp", "badacp", "noacp"):
        primary = dict(id="third", runtime="antigravity", kind="antigravity_login", revision=7, synthetic=True)
    config = dict(runtime=primary["runtime"])
    attempt = dict(id=case, bot="agent-" + case, prompt=case, config=config, lease_seconds=60,
                   subscriptions=[dict(primary, source="agent")], attempt_credential_required=True,
                   attempt_credential=dict(primary, billing="api" if case.startswith("api") else "subscription"),
                   fixture_environment=dict(TICO_FIXTURE_CASE=case))
    if case in ("held", "limited"):
        config["fallback"] = dict(harness="claude", model="fallback")
        if case == "held":
            config["primary_held"] = "2099-01-01T00:00:00Z"
    if case in ("shell", "bad-shell", "optional-shell"):
        attempt["subscriptions"].append(dict(codex, source="agent"))
        if case != "optional-shell":
            attempt["attempt_credential"]["shell"] = dict(codex, revision=2 if case == "shell" else 1)
    if case in ("shellonly", "badonly", "extraonly", "apikeyonly"):
        attempt.pop("attempt_credential_required")
        attempt["subscriptions"] = [dict(codex, source="agent")]
        attempt["attempt_credential"] = dict(shell=dict(codex, revision=1 if case == "badonly" else 2))
        if case == "extraonly":
            attempt["attempt_credential"]["extra"] = True
        if case == "apikeyonly":
            attempt["attempt_credential"]["shell"]["kind"] = "openai_key"
            attempt["subscriptions"][0]["kind"] = "openai_key"
    if case in ("acp", "badacp", "wrongformat"):
        attempt["attempt_credential"]["encoding"] = "invalid" if case == "badacp" else "unified"
    edits = dict(wrong=dict(id="other"), kind=dict(kind="claude_login"),
                 runtime=dict(runtime="codex"), stale=dict(revision=1), extra=dict(unexpected="unused"),
                 unmarked=dict(synthetic=False))
    if case in edits:
        attempt["attempt_credential"].update(edits[case])
    if case == "agent":
        attempt["subscriptions"][0]["source"] = "other"
    if case == "missing":
        attempt.pop("attempt_credential")
    if case == "null":
        attempt["attempt_credential"] = None
    if case == "absent":
        attempt.pop("subscriptions")
    return attempt


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if "credential-runtime" in self.path:
            self.server.fetch += 1
        self.reply([] if self.path.endswith("/assignments") else {})

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            hub.offers.append(body["capabilities"])
        if self.path.endswith("/jobs/claim") and hub.queue:
            return self.reply(dict(attempt=job(hub.queue.pop(0))))
        if self.path.endswith("/events"):
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/runner-claude-logins"):
            hub.live.extend(body["live"])
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = body
        self.reply({})


child = r"""
import json, os, sys
from pathlib import Path
kind = Path(__file__).stem
root = Path(__file__).resolve().parents[1]
case = os.environ["TICO_FIXTURE_CASE"]
with (root / "trace").open("a") as trace:
    print(kind, case, file=trace)
names = {provider: os.environ.get("TICO_FIXTURE_" + provider.upper() + "_SLOT") for provider in ("claude", "codex")}
expected = {"claude", "codex"} if case == "shell" else set() if kind == "antigravity" else {kind}
if case == "shellonly":
    expected = {"codex"}
assert {k for k, v in names.items() if v} == expected
assert len(set(names[k] for k in expected)) == len(expected)
for provider in expected:
    path = Path(names[provider])
    assert path.parent == Path("state-payer") and (root / path / "fixture-format").read_text() == "attempt"

def emit(**data):
    print(json.dumps(data), flush=True)

def receive():
    return json.loads(sys.stdin.readline())

if kind == "claude":
    receive()
    emit(type="result", result="ok", usage=dict(input_tokens=3, output_tokens=1))
elif kind == "antigravity":
    home = Path(sys.argv[sys.argv.index("--gemini-dir") + 1])
    assert home.parent == Path("state-payer") and home.name.startswith("acp-plan-")
    assert (root / home / "fixture-format").read_text() == "unified"
    init = receive()
    assert init["method"] == "initialize"
    emit(id=init["id"], result={})
    auth = receive()
    assert auth["method"] == "authenticate"
    emit(id=auth["id"], result={})
    session = receive()
    assert session["method"] == "session/new"
    option = dict(id="model", type="select", currentValue="gemini-4-neon", options=[dict(value="gemini-4-neon")])
    emit(id=session["id"], result=dict(sessionId="fixture", configOptions=[option]))
    prompt = receive()
    assert prompt["method"] == "session/prompt"
    emit(id=prompt["id"], result=dict(stopReason="end_turn", usage=dict(inputTokens=20, outputTokens=3)))
else:
    emit(id=receive()["id"], result={})
    assert receive()["method"] == "initialized"
    emit(id=receive()["id"], result=dict(thread=dict(id=case)))
    emit(id=receive()["id"], result=dict(turn=dict(id="turn")))
    emit(method="turn/started", params=dict(threadId=case, turn=dict(id="turn")))
    usage = dict(inputTokens=4, cachedInputTokens=1, outputTokens=1, totalTokens=5)
    emit(method="thread/tokenUsage/updated", params=dict(threadId=case, turnId="turn",
         tokenUsage=dict(last=usage, total=usage)))
    turn = dict(id="turn", status="completed")
    if case == "limited":
        turn.update(status="failed", error=dict(message="Usage limit", codexErrorInfo="rateLimitExceeded"))
    emit(method="turn/completed", params=dict(threadId=case, turn=turn))
sys.stdin.read()
"""


def exercise(root, hub, enabled):
    launch = ["ordinary", "shell", "held", "limited", "apiopen", "apianthropic", "login", "acp",
              "shellonly", "optional-shell"] if enabled else []
    refuse = ["missing", "null", "absent", "agent", "wrong", "kind", "runtime", "stale", "bad-shell", "extra",
              "unmarked", "badacp", "noacp", "wrongformat", "badonly", "extraonly",
              "apikeyonly"] if enabled else ["disabled"]
    hub.queue, hub.live, hub.fetch, hub.offers, hub.done = launch + refuse, [], 0, [], {}
    (root / "fake").mkdir()
    for kind in ("claude", "codex", "antigravity"):
        (root / "fake" / f"{kind}.py").write_text(child)
    config = dict(runner_id="payer", url=f"http://127.0.0.1:{hub.server_port}", capacity=1,
                  synthetic_plans=True, synthetic_accounts=True, synthetic_attempt_plans=enabled)
    (root / "runner.json").write_text(json.dumps(config))
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 35
        while len(hub.done) != len(launch) + len(refuse):
            assert worker.poll() is None and time.monotonic() < end, ("unsettled payer", len(hub.done))
            time.sleep(.03)
    finally:
        worker.terminate()
        assert worker.wait(timeout=10) == 0
    assert hub.offers and not hub.live and not hub.fetch
    assert all(("attempt_credentials_v1" in caps) == enabled for caps in hub.offers)
    for case in refuse:
        result = hub.done[case]
        assert result["outcome"] == "interrupted" and result["yielded"] is True, case
        assert "fallback" not in result and "auth_rejected" not in result
    for case in launch:
        result = hub.done[case]
        assert result["outcome"] == ("failed" if case == "limited" else "completed"), case
        target = "api" if case.startswith("api") or case == "shellonly" else "subscription"
        assert "fallback" not in result and result["usage"]["billing"] == target, case
        if case == "limited":
            assert result["limited"]
    trace = root / "trace"
    observed = trace.read_text().splitlines() if trace.is_file() else []
    assert observed == [job(case)["config"]["runtime"] + " " + case for case in launch]
    assert not list((root / "state-payer").glob("attempt-plan-*"))
    assert not list((root / "state-payer").glob("acp-plan-*"))


with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for enabled in (False, True):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-payer-", dir="/tmp") as tmp:
                exercise(Path(tmp), server, enabled)
    finally:
        server.shutdown()
        thread.join(timeout=5)
print("Managed payer identity, missing labels, shell marker, held primary and no fallback passed")
