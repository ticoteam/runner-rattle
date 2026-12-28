"""Login relay transitions use only explicit synthetic status labels."""
from pathlib import Path
import json
import subprocess
import sys

assert __debug__
binary = Path(sys.argv[1]).resolve()
child = "svc-auth-1"
login = dict(id="demo", runtime="codex", kind="connect", synthetic=True)
tick = dict(op="tick")
end = dict(op="exit", id=child, code=0)
ready = dict(op="readiness")
operator = dict(type="chatgpt", email="first@example.test", planType="Demo")
settings = dict(synthetic_accounts=True, runtimes=dict(codex=dict(
    synthetic=True, installed=True, authenticated="ready", account=operator)))


def message(**payload):
    raw = dict(synthetic=True, text="discard-this", code="discard-this", url="discard-this", **payload)
    return dict(op="in", id=child, line=json.dumps(raw))


def answer(status, state="", tag="progress"):
    return dict(op="answer", id=child, status=status, tag=tag, body=dict(state=state))


def run(*events, request=login):
    opening = [tick, dict(op="answer", id="svc-auth-poll", tag="logins", status=200,
                          body=dict(logins=[request])), tick]
    data = json.dumps(dict(config=settings, events=[*opening, *events])) + "\n"
    proc = subprocess.run([binary, "--accounts"], text=True, input=data, timeout=10,
                          capture_output=True, check=True)
    assert "discard-this" not in proc.stdout and "claude.invalid" not in proc.stdout
    states = json.loads(proc.stdout)["states"][3:]
    for state in states:
        if "readiness" in state:
            row = state["readiness"]["runtimes"]["codex"]
            assert row["account"]["email"] == "first@example.test" and row["authenticated"] == "ready"
    return [a for row in states for a in row["actions"] if a.get("id") == child]


def connect():
    waiting = message(phase="waiting")
    result = message(verified=True, account=dict(operator, email="second@example.test"))
    progress = run(message(phase="starting"), tick, answer(200), waiting, tick, waiting, tick,
                   answer(503), dict(tick, at_ms=1999), dict(tick, at_ms=2000),
                   result, end, tick, answer(200), tick, ready)
    assert [a["body"]["state"] for a in progress] == ["starting", "waiting", "waiting", "done"]
    assert progress[1] == progress[2] and progress[-1]["tag"] == "result"
    assert all(a["body"]["lines"] == [] and not a["body"]["code"] and not a["body"]["url"] for a in progress)
    canceled = run(waiting, tick, answer(200, "cancelled"), tick, end, tick, ready)
    assert len(canceled) == 2 and canceled[-1]["signal"] == "KILL"


def blocked():
    for category in ["provider_refused", "account_on_hold", "oauth_code_rejected", "oauth_network_error",
                     "plan_selection", "unified_active", "ineligible", "discard-this"]:
        rows = run(message(phase="checking"), tick, answer(200), message(phase="blocked", category=category),
                   tick, end, tick, answer(422, tag="result"), tick, answer(200, tag="result"), tick, ready)
        assert len(rows) == 4 and rows[1]["signal"] == "KILL"
        first, second = [a["body"] for a in rows[-2:]]
        assert first["state"] == "failed" and first["message"]
        assert second == {k: v for k, v in first.items() if k != "trace"}
        trace = first["trace"]
        assert trace["category"] == (category if category != "discard-this" else "cli_stopped")
        assert trace["screen"] == ""
        assert [a["phase"] for a in trace["phases"]] == ["checking", "blocked"]


def callback():
    request = dict(login, runtime="claude")
    full = "https://claude.invalid/cai/oauth/authorize?"
    page = "https%3A%2F%2Fplatform.claude.invalid%2Foauth%2Fcode%2Fcallback"
    other = "https%3A%2F%2Fother.invalid%2Foauth%2Fcode%2Fcallback"
    short = "https://claude.invalid/oauth/authorize?z-" + "a" * 43
    for allowed in (full + "state=demo&redirect_uri=" + page, short, short + "&state=fixture"):
        rows = run(message(phase="waiting", fixture_link=allowed), tick, answer(200),
                   message(verified=True), end, tick, request=request)
        assert [r["body"]["state"] for r in rows] == ["waiting", "done"]
        assert all(not r["body"]["url"] and not r["body"]["lines"] for r in rows)
    for invalid in (full + "state=" + page + "&redirect_uri=" + other,
                    full + "redirect_uri=" + page + "&redirect_uri=" + page,
                    full + "redirect_uri=" + page.replace(".invalid", ".invalid:443"),
                    full + "redirect_uri=" + page + "%2Fextra", short + "&redirect_uri=" + other,
                    short + "&redirect%5Furi=" + other, short + "#ignored", None):
        rows = run(message(phase="waiting", fixture_link=invalid), tick, end, tick, request=request)
        assert rows[0]["signal"] == "KILL"
        assert rows[1]["body"]["state"] == "failed" and rows[1]["body"]["trace"]["screen"] == ""


connect()
callback()
blocked()
print("Synthetic login updates, rejection summaries and retry preserved the original login")
