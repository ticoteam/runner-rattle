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


def run(*events, settings=config):
    text = json.dumps(dict(config=settings, events=events)) + "\n"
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


def claude_usage():
    # A single turn has a plan window and individual model limits.
    window = dict(utilization=57.5, resets_at="2024-01-04T00:00:00Z")
    model = dict(percent=101, resets_at=window["resets_at"], scope=dict(model=dict(display_name="Model B")))
    first = dict(model, is_active=False, scope=dict(model=dict(display_name="Model A")))
    weekly = dict(id="item_1", usable_now=True, resets_left=600, type="weekly",
                  ends_at="2024-01-06T00:00:00+02:00")
    grants = [weekly, dict(weekly, id="item_2", resets_left=2000), dict(weekly, id="item_3", ends_at=None),
              dict(weekly, id="item_4", ends_at="2024-01-01T00:00:00Z"),
              dict(weekly, id="item_5", ends_at="2024-02-30T00:00:00Z"),
              dict(weekly, id="item_6", ends_at="2024-01-0١T00:00:00Z"),
              dict(weekly, id="item_7", paused=True), dict(weekly, id="item_8", usable_now=False),
              dict(weekly, id="item_9", type="session", resets_left=1)]
    block = dict(eligible=True, next_grant_id="item_1", grants=grants)
    data = dict(op="weekly", synthetic=True, seven_day=window, limits=[first, model], cedar_ember=block)
    many = [dict(weekly, id=f"item_{day}", ends_at=f"2024-01-{day:02d}T00:00:00Z", resets_left=1)
            for day in range(2, 23)]
    states = run(data, dict(data, cedar_ember=dict(block, next_grant_id="item_7")),
                 dict(data, cedar_ember=dict(block, grants=many, next_grant_id="item_2")),
                 dict(data, seven_day=None))
    got, paused, grouped, failed = (s["actions"][0] for s in states)
    assert got["weekly"]["used_percent"] == 57.5 and got["scoped_model"] == "Model A"
    assert len(got["models"]) == 1 and got["models"][0]["used_percent"] == 100
    assert got["models"][0]["model"] == "Model B" and "item_" not in json.dumps(got)
    credits = got["reset_credits"]
    assert credits["available"] == 2201 and credits["next_expires_at"] == "2024-01-05T22:00:00+00:00"
    assert [g["count"] for g in credits["options"]] == [1, 1600, 600]
    assert paused["reset_credits"] is None and failed["state"] == "failed"
    assert grouped["reset_credits"]["available"] == len(grouped["reset_credits"]["options"]) == 21


def usage_catalog():
    def read(job, frame):
        request = dict(id="read", subscription="plan", synthetic=True, **job)
        child = "svc-auth-1"
        rows = run(tick, answer("claude", dict(usage=[request])), tick,
                   dict(op="in", id=child, line=json.dumps(frame)),
                   dict(op="exit", id=child, code=0), tick)
        action = rows[-1]["actions"][0]
        assert action["path"] == "runner-claude-logins/plan/usage"
        return action["body"]

    job = dict(provider="codex", models=True)
    model = dict(model="demo", displayName="Demo", defaultReasoningEffort="low",
                 supportedReasoningEfforts=[dict(reasoningEffort="low")])
    data = dict(usage, model_pages=[dict(data=[dict(id="old")])],
                refreshed_pages=[dict(nextCursor="next", data=[model]),
                                 dict(data=[model, dict(id="other"), dict(id="hidden", hidden=True)])])
    shown = read(job, data)
    assert [m["slug"] for m in shown["codex_models"]] == ["demo", "other"]
    assert "display_name" not in shown["codex_models"][0]
    assert set(shown["seven_day"]) == {"used_percent", "resets_at"}
    assert read(dict(job, display_names=True), data)["codex_models"][0]["display_name"] == "Demo"
    assert "codex_models" not in read(dict(job, models=False), data)
    assert "codex_models" not in read(job, dict(data, refreshed_pages=[dict(error="failed")]))
    assert read(job, dict(data, refreshed_pages=[dict(data=[])]))["codex_models"] == []
    week = dict(percent=25, resets_at="2024-01-05T00:00:00Z")
    model = dict(resolvedModel="claude-demo", displayName="Demo")
    init = dict(response=dict(subtype="success", request_id="tico-models", response=dict(models=[model])))
    data = dict(synthetic=True, verified=True, seven_day=week, initialize=init,
                limits=[dict(week, scope=dict(model=dict(display_name="Demo")))])
    job = dict(provider="claude", models=True)
    assert "scoped_model" not in read(job, data)
    shown = read(dict(job, scoped_model=True), data)
    assert shown["scoped_model"] == "Demo" and shown["claude_models"][0]["slug"] == "claude-demo"
    assert "claude_models" not in read(job, dict(data, initialize=None))
    # A valid-looking result followed by a failed exit cannot occupy the
    # plan's cache. Only the first verified result is reused within an hour.
    schedule = [tick]
    for i, (slug, code) in enumerate([("discard", 1), ("current", 0), ("later", 0)], 1):
        request = dict(job, id=f"read-{i}", subscription="fixture", synthetic=True)
        child = f"svc-auth-{i}"
        init["response"]["response"]["models"] = [dict(resolvedModel=slug)]
        schedule.extend([answer("claude", dict(usage=[request])), tick,
                         dict(op="in", id=child, line=json.dumps(data)),
                         dict(op="exit", id=child, code=code), tick])
    rows = run(*schedule)
    reports = [a["body"] for row in rows for a in row["actions"] if a.get("tag") == "result"]
    assert reports[0]["state"] == "failed"
    assert [r["claude_models"][0]["slug"] for r in reports[1:]] == ["current", "current"]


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
    assert rows[7]["actions"][0]["body"]["state"] == "signed_in"
    assert rows[7]["probe"] and not rows[10]["probe"]
    assert not rows[9]["actions"] and rows[10]["actions"][-1] == rows[7]["actions"][0]
    denied = run(*ready, answer("result", dict(state="cancelled"), child=child), tick)
    assert not denied[-1]["profiles"][0]["runtimes"]["codex"]["signed_in"]
    cancel = run(*opening, answer("logins", dict(logins=[])), tick)
    assert cancel[-1]["actions"][0]["signal"] == "KILL"
    failure = run(*opening, dict(op="exit", id=child, code=0), tick)
    assert failure[-1]["actions"][0]["body"]["state"] == "failed"
    assert failure[-1]["probe"]
    limited = run(tick, answer("refresh", dict(refreshes=[login])), tick, dict(tick, at_ms=15_000))
    assert any(a.get("signal") == "KILL" for a in limited[-1]["actions"])
    remove = dict(login, kind="remove", profile="other")
    approval = answer("result", dict(state="finishing"), child=child)
    rows = run(tick, answer("logins", dict(logins=[remove])), tick, approval, tick, *finish)
    assert rows[2]["actions"][0]["body"]["state"] == "finishing"
    assert rows[4]["actions"][0]["args"] == ["remove", "codex", "other"]
    assert [p["name"] for p in rows[5]["profiles"]] == ["demo", "other"]
    assert [p["name"] for p in rows[7]["profiles"]] == ["demo"]


def removal():
    child = "svc-auth-1"
    remove = dict(login, kind="remove", profile="other")
    second = dict(remove, runtime="claude", id="other-attempt", kind="sign_out")
    offered = answer("logins", dict(logins=[remove, second]))
    approval = answer("result", dict(state="finishing"), child=child)
    finish = [dict(op="in", id=child, line=json.dumps(account)), dict(op="exit", id=child, code=0), tick]
    for status in ["ready", "unknown", "missing"]:
        other = dict(profiles=dict(other=dict(authenticated=status)))
        settings = dict(config, runtimes=dict(config["runtimes"], claude=other))
        # A second login request on another runtime must not overlap a removal.
        # Once confirmed the operation survives a late server cancellation.
        rows = run(tick, offered, tick, approval, tick, answer("logins", dict(logins=[])), *finish,
                   settings=settings)
        assert [a["body"]["state"] for a in rows[2]["actions"]] == ["finishing", "failed"]
        assert rows[4]["actions"][0]["args"] == ["remove", "codex", "other"]
        assert rows[-1]["actions"][0]["body"]["state"] == "done"
        profiles = {p["name"]: p["runtimes"] for p in rows[-1]["profiles"]}
        if status == "missing":
            assert "other" not in profiles
        else:
            assert not profiles["other"]["codex"]["signed_in"]
            assert profiles["other"]["claude"]["signed_in"] == (status == "ready")
        reversed_jobs = answer("logins", dict(logins=[second, remove]))
        rows = run(tick, reversed_jobs, tick, settings=settings)
        assert rows[-1]["actions"][0]["args"] == ["sign_out", "claude", "other"]
        assert rows[-1]["actions"][1]["body"]["state"] == "failed"
    offered = answer("logins", dict(logins=[remove]))
    denied = run(tick, offered, tick, dict(approval, status=409), tick)
    assert not any(a.get("op") == "spawn" for s in denied for a in s["actions"])
    assert denied[-1]["profiles"][1]["runtimes"]["codex"]["signed_in"]
    unverified = run(tick, offered, tick, approval, tick, dict(op="exit", id=child, code=0), tick)
    assert unverified[-1]["actions"][0]["body"]["state"] == "failed"
    assert unverified[-1]["profiles"][1]["runtimes"]["codex"]["signed_in"]
    shared = dict(config, profiles=dict(other=dict(dir="profiles/other", share_operator=True)))
    for settings in [shared, dict(config, default_profile="other")]:
        assert run(tick, offered, tick, settings=settings)[-1]["actions"][0]["body"]["state"] == "failed"
    for kind in ["sign_in", "switch", "connect"]:
        request = answer("logins", dict(logins=[dict(login, kind=kind)]))
        denied = run(tick, dict(op="beat", computer_logins_v1=True), request, tick)
        assert denied[-1]["actions"][0]["body"]["state"] == "failed"


def selections():
    settings = dict(config, profiles={n: dict(dir="profiles/" + n) for n in ("demo", "other", "primary")},
                    default_profile="primary", bot_profiles={"bot": "other"})
    request = dict(op="select", bot="bot", config=dict(runtime="codex"))
    modern = dict(request, profile="demo", computer_logins_v1=True)
    cases = [request, modern, dict(modern, turn=True), dict(request, profile="absent"),
             dict(request, profile="demo", turn=True), dict(request, profile="other", turn=True),
             dict(request, profile="other", turn=True, config=dict(runtime="pi")),
             dict(request, bot="unassigned")]
    result = run(*cases, settings=settings)
    assert [row["actions"][0] for row in result] == ["other", "demo", "primary", None,
                                                     None, "other", None, "primary"]
    settings["features"] = {"computer_logins_v1": True}
    result = run(modern, request, settings=settings)
    assert [row["actions"][0] for row in result] == ["primary", "other"]


def plan_pages():
    attempts = [dict(op="start", id=f"a-{i}", synthetic_subscription=dict(
        synthetic=True, runtime="claude", kind="claude_login", id=f"plan-{i}", revision=2))
        for i in range(50)]
    attempts.append(dict(op="start", id="a-50", synthetic_subscription=dict(
        synthetic=True, runtime="codex", kind="codex_login", id="plan-50", revision=2)))
    first = answer("claude", dict(revisions=[dict(synthetic=True, subscription="plan-3", revision=3)]))
    rows = run(*attempts, tick, first, tick, answer("claude-page", {}, 503), tick)
    initial = next(a for a in rows[-5]["actions"] if a.get("tag") == "claude")
    assert len(initial["body"]["live"]) == 50
    assert rows[-3]["actions"][0]["body"]["live"] == [dict(subscription="plan-50", revision=2)]
    assert rows[-3]["actions"][0]["tag"] == "claude-page"
    assert rows[-1]["live"][3]["revision"] == 3
    assert rows[-1]["actions"][0]["body"]["live"][3]["revision"] == 3
    # Jobs repeated on the second response were already offered once.
    duplicate = dict(usage=[dict(id="one", provider="codex", synthetic=True, subscription="held")])
    rows = run(*attempts, tick, answer("claude", duplicate), tick,
               answer("claude-page", dict(usage=[dict(duplicate["usage"][0], id="two")])), tick)
    assert sum(a.get("op") == "spawn" for row in rows for a in row["actions"]) == 1
    rows = run(tick, answer("claude", {}, 422), dict(op="hint", channel="claude_logins"),
               dict(tick, at_ms=599999), dict(tick, at_ms=600000))
    assert not rows[-2]["actions"] and rows[-1]["actions"][0]["tag"] == "claude"


def acknowledgments():
    child = "svc-auth-1"
    request = dict(subscription="plan", lease="refresh", revision=4, synthetic=True)
    turn = dict(op="start", id="a", synthetic_subscription=dict(synthetic=True, id="plan",
                kind="claude_login", runtime="claude", revision=4))
    issued = answer("claude", dict(refreshes=[request, request, dict(request, lease="../x")]))
    start = [turn, dict(turn, id="b"), tick, issued, tick]
    respond = dict(op="in", id=child, line=json.dumps(dict(synthetic=True, verified=True, rotated=True)))
    exit_ok = dict(op="exit", id=child, code=0)
    done = answer("result", dict(stored=True, revision=5), child=child)
    body = dict(lease="refresh", revision=4, state="succeeded")
    prepared = [*start, respond, exit_ok, tick]
    rows = run(*prepared, answer("result", {}, 429, child), dict(tick, at_ms=1999),
               dict(tick, at_ms=2000), done, dict(op="end", id="a"), tick, tick)
    assert len(rows[4]["actions"]) == 1
    assert rows[4]["actions"][0]["args"] == ["recheck", "claude", ""]
    assert rows[7]["actions"][0]["body"] == body and rows[7]["live"][0]["revision"] == 4
    assert not rows[9]["actions"] and rows[10]["actions"] == rows[7]["actions"]
    assert rows[11]["live"] == rows[12]["live"] == [dict(subscription="plan", revision=5)]
    assert rows[-1]["actions"][0]["body"]["live"] == rows[12]["live"]
    for refused in [dict(done, body=dict(stored=False)), dict(done, status=403)]:
        result = run(*prepared, refused)
        assert result[-1]["live"][0]["revision"] == 0
        later = run(*prepared, dict(op="rotate", id="plan", revision=6), refused)
        assert later[-1]["live"][0]["revision"] == 6
    failed = run(*start, dict(respond, line=json.dumps(dict(synthetic=True, verified=True))), exit_ok, tick)
    assert failed[-1]["actions"][0]["body"] == dict(body, state="failed")
    timed = run(*start, dict(tick, at_ms=59999), dict(tick, at_ms=60000))
    assert not timed[-2]["actions"] and timed[-1]["actions"][0]["signal"] == "KILL"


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


def warm_identity():
    profile = dict(dir="profiles/other", share_operator=False)
    settings = dict(config, profiles=dict(other=profile))
    plan = dict(synthetic=True, kind="claude_login", runtime="claude", id="alpha", revision=4)
    turn = dict(config=dict(runtime="claude"), profile="other", synthetic_subscription=plan)
    host = dict(op="host", attempt=turn)
    change = dict(op="replace", runtime="claude", profile="other")
    beta = dict(host, attempt=dict(turn, synthetic_subscription=dict(plan, id="beta")))
    rows = run(host, dict(change, profile=""), host, change, host, beta, settings=settings)
    first, same, replaced, moved = [rows[i]["actions"][0] for i in (0, 2, 4, 5)]
    assert first == same and first != replaced and replaced != moved
    shared = dict(settings, profiles=dict(other=dict(profile, share_operator=True)))
    rows = run(host, dict(change, profile=""), host, settings=shared)
    mixed, changed = [rows[i]["actions"][0] for i in (0, 2)]
    assert mixed != first and mixed != changed

    events = []
    for i, identity in enumerate([first, same, replaced, moved, mixed, changed]):
        aid = f"turn-{i}"
        events.extend([dict(op="claim", aid=aid, thread="room", inputs=json.dumps(identity)),
                       dict(op="start", aid=aid), dict(op="finish", aid=aid)])
    result = subprocess.run([binary, "--lifecycle"], input=json.dumps(dict(events=events)) + "\n",
                            check=True, text=True, timeout=10, capture_output=True)
    states = json.loads(result.stdout)["states"]
    assert all(s["ok"] for s in states)
    assert [s["handle"] for s in states[1::3]] == [1, 1, 2, 3, 4, 5]


def plan_week():
    child = "svc-auth-1"
    job = dict(id="check", runtime="claude", synthetic=True, subscription="plan")
    opening = [tick, answer("refresh", dict(refreshes=[job])), tick]

    def report(*events):
        data = dict(synthetic=True, verified=True, events=list(events))
        return [dict(op="in", id=child, line=json.dumps(data)), dict(op="exit", id=child, code=0), tick]

    short = dict(type="rate_limit_event", rate_limit_info=dict(rateLimitType="five_hour", resetsAt=epoch))
    earlier = dict(type="rate_limit_event", rate_limit_info=dict(
        rateLimitType="seven_day", resetsAt=epoch, utilization=.01))
    later = dict(type="rate_limit_event", rate_limit_info=dict(rateLimitType="five_hour",
        unifiedWindows=dict(five_hour=dict(utilization=.10, resetsAt=epoch + 3600),
                            seven_day=dict(utilization=.42, resetsAt=epoch + 86400))))
    missing = dict(type="rate_limit_event", rate_limit_info=dict(rateLimitType="seven_day", utilization=.7))
    for invalid in [[short], [missing], ["invalid"]]:
        assert run(*opening, *report(*invalid))[-1]["actions"][0]["body"]["state"] == "failed"
    full = [*opening, *report(earlier, later, missing, dict(type="result", result="ignored"))]
    rows = run(*full, answer("result", {}, 503, child), dict(op="hint", channel="refresh"), tick,
               dict(tick, at_ms=2000), answer("result", {}, 409, child), tick)
    reply = rows[5]["actions"][0]
    assert reply["path"] == "runner-subscription-refreshes/check/report"
    assert reply["body"] == dict(state="succeeded", runtime="claude", profile="", subscription="plan",
                                  plan=dict(used_percent=42, resets_at="2024-01-02T00:00:00+00:00"))
    assert not rows[8]["actions"] and rows[9]["actions"] == [reply]
    assert rows[-1]["actions"][0]["tag"] == "refresh"
    timed = run(*opening, dict(tick, at_ms=89999), dict(tick, at_ms=90000))
    assert not timed[-2]["actions"] and timed[-1]["actions"][0]["signal"] == "KILL"
    # Retain the short window and verified account for the profile report.
    data = dict(usage, account=account["account"])
    rows = run(tick, dict(op="beat", subscription_usage_sources=True),
               answer("refresh", dict(refreshes=[dict(login, profile="other")])), tick,
               dict(op="in", id=child, line=json.dumps(data)), dict(op="exit", id=child, code=0), tick)
    summary = rows[-1]["profiles"][1]["runtimes"]["codex"]
    assert summary["weekly"]["origin"] == summary["five_hour"]["origin"] == "login"
    assert summary["account"]["email"] == "fixture@example.test"
    assert summary["account"]["checked_at"] == "2024-01-01T00:00:00+00:00"
    body = rows[-1]["actions"][0]["body"]
    assert set(body) == {"weekly", "state", "profile", "runtime"} and "origin" not in body["weekly"]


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
        if self.path.endswith("/runners/assignments") and self.server.doctor:
            self.reply([dict(bot="test", state="active", runner_id="registration",
                             config=dict(runtime="codex", harness="unsupported"))])
        elif self.path.endswith("/runners/me/repositories") and self.server.doctor:
            self.reply(dict(repositories=[dict(full_name="Org/Repo"), dict(full_name="../bad")]))
        elif self.path.endswith("/runners/eligible") and self.server.doctor:
            self.reply([dict(bot="one", team="a", generation=5),
                        dict(bot="here", team="a", runner_id="registration", generation=6),
                        dict(bot="other", team="b", generation=7)])
        elif self.path.endswith("/runner-logins"):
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
            elif data["label"] == "structured" and "device_id" in data:
                self.reply(dict(error=dict(detail=dict(field="body.device_id", reason="Extra input"))), 422)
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
        elif self.path.endswith("/runners/heartbeat"):
            runtime = data["readiness"]["runtimes"]["codex"]
            self.server.reports.append(runtime)
            if len(self.server.reports) == 1:
                self.reply(dict(subscription_accounts=True))
                return
            if "weekly" in runtime or "key" in runtime:
                field = "weekly" if "weekly" in runtime else "key"
                path = "body.readiness.StructuredReadiness.runtimes.codex."
                self.reply(dict(error=dict(detail=path + field + ": Extra input")), 422)
                return
            self.reply(dict(subscription_accounts=True))
        elif self.path.endswith("/runner-logins/fixture/report"):
            if data["state"] == "finishing":
                # Simulate an edit by a separate local fixture. Only profile
                # keys may change for a running process.
                saved = json.loads(self.server.registration.read_text())
                saved["profiles"]["live"] = dict(dir="profiles/live")
                saved["capacity"] = 250
                self.server.registration.write_text(json.dumps(saved))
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
            profiles = {p["name"]: p["runtimes"]["codex"] for p in data.get("profiles", [])}
            if profiles.get("demo", {}).get("signed_in") and "live" in profiles:
                assert not profiles["live"]["signed_in"] and data["capacity"] != 250
                done.set()


def registration(root, cmd, url):
    (root / "fixture.json").write_text(json.dumps(dict(code="synthetic", synthetic_device_id=True)))

    def call(name, *args, ok=True):
        result = subprocess.run([*cmd, "--config", name + ".json", *args], timeout=10,
                                capture_output=True, text=True)
        assert (result.returncode == 0) == ok
        if ok:
            return json.loads(result.stdout)

    for label in ["invalid", "legacy", "structured", "modern"]:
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
        ("invalid", True), ("legacy", True), ("legacy", False),
        ("structured", True), ("structured", False), ("modern", True)]
    for name in ["a--b", "UP", "-bad", "x" * 81, "bad.", "a_b"]:
        call("modern", "profile", "add", name, ok=False)
    assert call("modern", "profile", "add", "--share-operator", "dev-1")["share_operator"]
    call("modern", "profile", "login", "dev-1", "codex", ok=False)
    assert call("modern", "profile", "add", "dev-2")["default_profile"] == "dev-1"
    assert call("modern", "profile", "list")["profiles"]["dev-2"]["dir"] == "profiles/dev-2"
    folder = root / "profiles" / "dev-2"
    assert json.loads((folder / "profile.json").read_text()) == dict(name="dev-2", share_operator=False)
    assert (folder / "claude").stat().st_mode & 0o777 == 0o700
    assert (folder / "claude/.claude").is_dir() and (folder / "codex").is_dir()
    assert not (folder / "antigravity").exists() and not (folder / "pi").exists()
    (folder.parent / "link").symlink_to(folder, target_is_directory=True)
    call("modern", "profile", "add", "link", ok=False)
    result = subprocess.run([*cmd, "--config", "modern.json", "doctor"], text=True,
                            capture_output=True, timeout=10)
    assert result.returncode == 1
    output = json.loads(result.stdout)
    assert output["credentials_directory"] == "bots/secrets"
    assert list(output) == ["runner_id", "checks", "readiness", "repositories", "credentials_directory", "note"]
    assert output["checks"] == [dict(output["readiness"]["bots"]["test"], bot="test")]
    assert not output["checks"][0]["ready"]
    assert any("does not run the unsupported harness" in s for s in output["checks"][0]["problems"])
    assert output["readiness"]["engine"]["name"] == "rattle"
    assert output["repositories"] == [dict(full_name="Org/Repo", state="cloning", last_fetch=None, size_mb=0)]
    assert not (root / "repository-fixture").exists()
    refresh = json.loads((root / "modern.json").read_text())
    refresh["synthetic_repository_sources"] = {"org/repo": "fixture"}
    (root / "inspect.json").write_text(json.dumps(refresh))
    folder = root / "repository-fixture"
    folder.mkdir()
    cached = dict(full_name="Org/Repo", state="ready", last_fetch=None, size_mb=1)
    index = folder / "index.json"
    index.write_text(json.dumps({"org/repo": dict(cached, private="omit-this")}))
    original = index.read_bytes()
    saved = subprocess.run([*cmd, "--config=inspect.json", "doctor"], text=True,
                           capture_output=True, timeout=10)
    assert saved.returncode == 1 and json.loads(saved.stdout)["repositories"] == [cached]
    assert index.read_bytes() == original and list(folder.iterdir()) == [index]
    base = [*cmd, "--config=modern.json", "adopt"]
    selected = subprocess.run([*base, "--team=a", "--bot", "other"], text=True, capture_output=True,
                              timeout=10, check=True)
    assert selected.stdout.splitlines() == ["Assigned one to this machine", "Assigned other to this machine"]
    absent = subprocess.run([*base, "--team", "missing"], text=True, capture_output=True, timeout=10)
    assert absent.returncode == 2 and "No eligible bots" in absent.stderr
    assert [body for path, body in frames if path.endswith("/runners/adopt")] == [
        dict(bot="one", expected_generation=5), dict(bot="other", expected_generation=7)]


def commands(root, cmd):
    (root / "timings").mkdir()
    summary = subprocess.run([*cmd, "--config=unset.json", "flight", "summary",
                              "--dir=timings", "--since=90s"], text=True,
                             capture_output=True, timeout=10, check=True)
    assert summary.stdout.startswith("No flight file")
    for args in [["--config=x.json", "adopt"], ["--config", "a", "--config", "b", "run"],
                 ["status", "--unrecognized"], ["run", "extra"], ["profile", "list", "unknown"],
                 ["adopt", "--team", "a", "--team", "b"], ["screen", "enabled"],
                 ["help", "missing"], ["profile", "unknown", "-h"],
                 ["worktree", "add"], ["worktree", "attach", "--bad", "path"],
                 ["worktree", "setup", "repo", "--task"], ["git-credential", "get", "get"],
                 ["profile", "login", "demo", "pi"], ["profile", "login", "demo", "antigravity"],
                 ["profile", "login", "absent", "codex"],
                 ["flight", "summary", "--dir=timings", "--since=-1m"],
                 ["enroll", "--label", "demo", "--projects", "bots"], []]:
        proc = subprocess.run([*cmd, *args], input="", text=True, capture_output=True, timeout=10)
        assert proc.returncode == 2 and "usage:" in proc.stderr and not proc.stdout, (args, proc.returncode)
    for args, expected in [(["--help"], "--config"), (["help", "profile"], "login"),
                           (["flight", "summary", "-h"], "--since"),
                           (["profile", "add", "--help"], "--share-operator"),
                           (["help", "profile", "login"], "claude  codex"),
                           (["worktree", "attach", "-h"], "attach PATH [--task TASK]"),
                           (["--config=absent.json", "-V"], "tico-runner 0.5.4")]:
        result = subprocess.run([binary, *args], text=True, capture_output=True, timeout=10, check=True)
        assert expected in result.stdout
    for action in ("store", "erase"):
        proc = subprocess.run([*cmd, "--config=unset.json", "git-credential", "--bot", "demo", action],
                              input="\n", text=True, capture_output=True, timeout=10, check=True)
        assert not proc.stdout and not proc.stderr
    result = subprocess.run([*cmd, "status", "--config=modern.json"], text=True, capture_output=True,
                            timeout=10, check=True)
    assert json.loads(result.stdout)["runner_id"] == "registration"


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
    assert len(keys) == 6


def exercise(root):
    (root / "fake").mkdir()
    (root / "fake" / "login.py").write_text(
        "import sys, json\n"
        "from pathlib import Path\n"
        "assert len(sys.argv) == 4 and sys.argv[2] == 'codex'\n"
        "if sys.argv[3] == 'demo':\n"
        "    assert Path.cwd() == Path.home() == Path(__file__).resolve().parents[1] / 'profiles/demo'\n"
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
        hub.doctor = True
        hub.headers_seen = []
        hub.release = root / "fake" / "release"
        hub.registration = root / "runner.json"
        hub.observed = []
        hub.reports = []
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        settings = dict(config, runner_id="sim", projects_dir="bots", url=f"http://127.0.0.1:{hub.server_port}")
        runtime = dict(config["runtimes"]["codex"], **account)
        runtime.update(usage, key=dict(name="DEMO_API_KEY", source="computer", extra="omit-this"))
        settings["runtimes"] = {"codex": runtime}
        (root / "runner.json").write_text(json.dumps(settings))
        cmd = [sys.executable, supervisor, "--root", root, "--binary", binary]
        subprocess.run([*cmd, "profile", "add", "demo"], timeout=10, check=True, stdout=subprocess.DEVNULL)
        registration(root, cmd, settings["url"])
        hub.doctor = False
        commands(root, cmd)
        output = subprocess.run([*cmd, "profile", "login", "demo", "codex"], text=True,
                                capture_output=True, timeout=12, check=True)
        assert json.loads(output.stdout)["signed_in"] and "omit-this" not in output.stdout
        runner = subprocess.Popen([*cmd, "run"], stdout=subprocess.DEVNULL)
        try:
            assert done.wait(10)
            assert completed.wait(12) and released.wait(5)
            before_grant, initial, reduced, accepted = hub.reports[:4]
            assert not {"weekly", "five_hour", "account"}.intersection(before_grant)
            assert before_grant["key"] == initial["key"]
            assert "weekly" in initial and "five_hour" in initial
            assert "weekly" not in reduced and "five_hour" not in reduced
            assert reduced["key"] == dict(name="DEMO_API_KEY", source="computer")
            assert "key" not in accepted and accepted["account"] == initial["account"]
            assert [row[0]["revision"] for row in hub.observed if row] == [3, 4]
            end = time.monotonic() + 5
            while time.monotonic() < end:
                reports = [data for path, data in frames if path.endswith("/report") or path.endswith("/usage")]
                if len(reports) >= 4:
                    break
                time.sleep(0.05)
            assert [r["state"] for r in reports if "lines" in r] == ["finishing", "signed_in"]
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
claude_usage()
usage_catalog()
session()
removal()
plan_pages()
acknowledgments()
warm_identity()
plan_week()
plans()
selections()
stale_reads()
refusals()
with tempfile.TemporaryDirectory(prefix="runner-rattle-accounts-", dir="/tmp") as tmp:
    exercise(Path(tmp))
print("Account labels, weekly windows, switch confirmation, cancellation, CLI and loopback reports passed")
