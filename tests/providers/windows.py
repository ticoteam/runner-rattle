"""Partial Codex plan windows, process handoff and supervised readiness."""
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from replay import fake, compare
from threads import Handler, ROOT
from wire import validate_completion

UPDATE = "account/rateLimits/updated"


def replay(binary):
    with fake(binary, "codex") as host:
        host.send("turn", prompt="one")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="main"))
        host.ack("turn/start", turn=dict(id="one"))

        def rates(**data):
            pos = len(host.events)
            host.incoming(dict(method=UPDATE, params=dict(rateLimits=data)))
            return [(e["plan_type"], e["window_minutes"], e["used_percent"], e["resets_at"])
                    for e in host.events[pos:] if e["kind"] == "rate_limits"]

        plan = dict(limitId="codex", planType="pro", primary=dict(usedPercent=10),
                    secondary=dict(usedPercent=40, resetsAt=1760030000))
        model = dict(limitId="codex_sample", primary=dict(usedPercent=100))
        reset = datetime.fromtimestamp(1760030000, timezone.utc).isoformat()
        full = [("pro", 300, 10, None), ("pro", 10080, 40, reset)]
        compare(rates(**model), [], "model without a plan")
        compare(rates(**plan), full, "full plan reading")
        compare(rates(**model), [], "ignore model")
        compare(rates(**plan), [], "unchanged snapshot")
        host.incoming(dict(method="turn/started", params=dict(threadId="main", turn=dict(id="one"))))
        compare(rates(**plan), full, "turn gets its own reading")
        compare(rates(primary=dict(usedPercent=45)), [("pro", 300, 45, None)], "update primary")
        compare(rates(primary=dict(usedPercent=10)), full[:1], "return to prior percent")
        compare(rates(secondary=None), [], "clear position")
        compare(rates(secondary=plan["secondary"]), full[1:], "restore position")
        compare(rates(primary=dict(usedPercent="10")), [], "omit missing number")
        compare(rates(primary=dict(usedPercent=-5), planType="go", secondary=dict(usedPercent=103)),
                [("go", 43200, 0, None), ("go", 10080, 100, None)], "default lengths and clamping")
        host.incoming(dict(method="turn/completed", params=dict(threadId="main", turn=dict(id="one"))))
        host.send("park")
        compare(rates(**plan), [], "parked update")
        host.send("turn", prompt="two")
        host.ack("turn/start", turn=dict(id="two"))
        host.incoming(dict(method="turn/started", params=dict(threadId="main", turn=dict(id="two"))))
        compare(rates(secondary=plan["secondary"]), full, "replay kept primary on next turn")
    print("PASS Codex plan window merge, turn and park")


FAKE = r'''
import json, sys

def emit(**fields):
    print(json.dumps(fields), flush=True)

def rpc(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    return frame.get("id")

def update(**fields):
    emit(method="account/rateLimits/updated", params=dict(rateLimits=fields))

emit(id=rpc("initialize"), result={})
rpc("initialized")
emit(id=rpc("thread/start"), result=dict(thread=dict(id="sample")))
emit(id=rpc("turn/start"), result=dict(turn=dict(id="one")))
emit(method="turn/started", params=dict(threadId="sample", turn=dict(id="one")))
update(limitId="codex", planType="plus", primary=dict(usedPercent=20, resetsAt=1760010000),
       secondary=dict(usedPercent=30, resetsAt=1760030000))
update(primary=dict(usedPercent=45, resetsAt=1760010000), secondary=dict(resetsAt=1760030000))
update(limitId="codex_sample", primary=dict(usedPercent=100, windowDurationMins=300, resetsAt=1760010000),
       secondary=dict(usedPercent=100, windowDurationMins=10080, resetsAt=1760030000))
emit(method="turn/completed", params=dict(threadId="sample", turn=dict(id="one", status="completed")))
sys.stdin.read()
'''


class Usage(Handler):
    def do_POST(self):
        hub = self.server
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        action = self.path.split("/")[-1]
        if action == "heartbeat":
            stats = row["readiness"]["runtimes"]["codex"]
            pair = tuple(stats.get(key, {}).get("used_percent") for key in ("five_hour", "weekly"))
            hub.reports.append((pair, stats))
            if pair == (45, 30):
                hub.reported.set()
            return self.reply(dict(subscription_accounts=True, subscription_usage_sources=True,
                                   subscription_usage_attempts=True))
        if action == "claim" and not hub.claimed:
            hub.claimed = True
            plan = dict(synthetic=True, runtime="codex", kind="codex_login", id="fixture", revision=1)
            return self.reply(dict(attempt=dict(id="partial", bot="fixture", prompt="ask", lease_seconds=60,
                              config=dict(runtime="codex"), synthetic_subscription=plan)))
        if action == "events":
            return self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        if action == "complete":
            hub.result = row["outcome"]
            hub.done.set()
        self.reply({})


def managed(binary, root, hub):
    hub.claimed, hub.reported, hub.done = False, Event(), Event()
    hub.reports = []
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="limits", synthetic_accounts=True,
                  fixture_epoch_s=1760000000, runtimes=dict(codex=dict(installed=True, authenticated="ready")))
    (root / "runner.json").write_text(json.dumps(config))
    (root / "fake").mkdir()
    (root / "fake/codex.py").write_text(FAKE)
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.done.wait(15) and hub.result == "completed"
        assert hub.reported.wait(25), ("missing merged windows", [pair for pair, _ in hub.reports])
    finally:
        child.terminate()
        assert child.wait(timeout=10) == 0
    prior = -1
    allowed = [(None, None), (20, 30), (45, 30)]
    for pair, stats in hub.reports:
        assert pair in allowed, ("unexpected window pair", pair)
        index = allowed.index(pair)
        assert index >= prior, ("window regression", allowed[prior], pair)
        prior = index
        if pair != (None, None):
            for key in ("five_hour", "weekly"):
                row = stats[key]
                assert row["subscription_id"] == "fixture" and row["attempt_id"] == "partial"
    assert prior == 2
    print("PASS partial Codex subscription usage and ignored model exhaustion")


LABEL_CHILD = r'''
import json, sys

def emit(**fields):
    print(json.dumps(fields), flush=True)

def rpc(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    return frame

emit(id=rpc("initialize")["id"], result={})
rpc("initialized")
emit(id=rpc("thread/start")["id"], result=dict(thread=dict(id="sample")))
start = rpc("turn/start")
case = start["params"]["input"][0]["text"]
emit(id=start["id"], result=dict(turn=dict(id="one")))
emit(method="turn/started", params=dict(threadId="sample", turn=dict(id="one")))
reason = dict(message="Request refused", codexErrorInfo="unauthorized")
if case == "changed":
    reason["message"] = "You have since logged out or signed in to another account."
if case == "plain":
    reason = dict(message="unexpected status 401 Unauthorized")
if case == "dead":
    reason = dict(message="Refresh expired. Please log out and sign in again.")
if case == "transient":
    reason = dict(message="OAuth lock_timeout")
if case == "edge":
    reason = dict(message="Error code 502 Cloudflare: overloaded synthetic-detail")
if case == "sample":
    reason = dict(message="Record 14296")
if case == "monthly":
    reason = dict(message="Monthly spend limit reached")
if case in ("today", "dated", "past", "disabled", "reading"):
    when = {"dated": "Oct 11th, 2025 12:05 AM", "past": "8:45 AM"}.get(case, "3:37 PM")
    reason = dict(message="You've hit your usage limit. Try again at " + when + ".",
                  codexErrorInfo="usageLimitExceeded")
    if case == "reading":
        emit(method="account/rateLimits/updated", params=dict(rateLimits=dict(limitId="codex",
             planType="plus", primary=dict(usedPercent=100, resetsAt=1760010000, windowDurationMins=300))))
if case == "retry":
    emit(method="error", params=dict(threadId="sample", turnId="one", error=reason, willRetry=True))
    turn = dict(id="one", status="completed")
else:
    turn = dict(id="one", status="failed", error=reason)
emit(method="turn/completed", params=dict(threadId="sample", turn=turn))
sys.stdin.read()
'''


class Labels(Handler):
    def do_POST(self):
        hub = self.server
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, action = self.path.split("/")[-2:]
        if action == "heartbeat":
            return self.reply(dict(subscription_accounts=True, turns_at_once=1))
        if action == "claim" and len(hub.ends) == hub.index and hub.index < len(hub.cases):
            case = hub.cases[hub.index]
            hub.index += 1
            plan = dict(synthetic=True, runtime="codex", kind="codex_login", id="fixture", revision=1)
            return self.reply(dict(attempt=dict(id=case, bot=case, prompt=case, lease_seconds=60,
                config=dict(runtime="codex"), synthetic_subscription=plan, run_failure=True,
                limit_resets_at=case != "disabled",
                synthetic_verification=case != "ordinary")))
        if action == "events":
            if "synthetic-detail" in json.dumps(row):
                hub.leaked = True
            return self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        if action == "complete":
            hub.ends[aid] = row
            self.reply({})
            if len(hub.ends) == len(hub.cases):
                hub.done.set()
            return
        self.reply({})


def labels(binary, root, hub):
    hub.ends, hub.index, hub.done = {}, 0, Event()
    hub.leaked = False
    resets = {"today": "2025-10-09T13:38:00+00:00", "dated": "2025-10-10T22:06:00+00:00",
              "past": None, "disabled": None,
              "reading": datetime.fromtimestamp(1760010000, timezone.utc).isoformat()}
    hub.cases = ("ordinary", "changed", "plain", "retry", "edge", "monthly", "sample",
                 "dead", "transient", *resets, "verified")
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="labels", synthetic_accounts=True,
                  synthetic_codex_zone=[dict(at=0, minutes=120)],
                  fixture_epoch_s=1760000000, runtimes=dict(codex=dict(installed=True, authenticated="ready")))
    (root / "runner.json").write_text(json.dumps(config))
    (root / "fake").mkdir()
    (root / "fake/codex.py").write_text(LABEL_CHILD)
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.done.wait(45), f"missing label result at case {hub.index}"
        assert not hub.leaked, "raw edge boilerplate"
        for case in hub.cases:
            row = hub.ends[case]
            validate_completion(row)
            assert row["outcome"] == ("completed" if case == "retry" else "failed"), "outcome " + case
            assert ("auth_rejected" in row) == (case in ("verified", "dead")), "verification " + case
            if case in resets:
                assert row["limited"] and row["failure"]["kind"] == "usage_limit", "limit " + case
                assert row.get("limit_resets_at") == resets[case], "reset " + case
                continue
            assert bool(row.get("limited")) == (case == "monthly"), "limit text " + case
            if case in ("verified", "ordinary"):
                assert row["failure"]["code"] == "api_error_401"
                assert row["failure"]["kind"] == "permission_error"
            else:
                assert row.get("failure", {}).get("code") != "api_error_401"
    finally:
        child.terminate()
        assert child.wait(timeout=10) == 0
    print("PASS synthetic Codex labels, active retry and changed sign-in")
    print("PASS refresh verification, outage, spend limit and incidental numbers")
    print("PASS Codex text reset dates, feature gate and account precedence")


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    replay(binary)
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Labels) as hub:
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            labels(binary, Path(tmp), hub)
        finally:
            hub.shutdown()
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Usage) as hub:
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            managed(binary, Path(tmp), hub)
        finally:
            hub.shutdown()
