"""Synthetic browser message transport. Both ends of the stream are inside the runner; no browser is started."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

URL = "http://127.0.0.1:8181/"
PAGES = [dict(url=URL, elements=[dict(role="link", href=URL + "page")]),
         dict(url=URL + "page", elements=[dict(role="textbox")])]
GONE = "the browser is not running"
STOPPED = "the browser stopped"


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def request(commands, script=None, synthetic="1"):
    row = dict(op="browser", pages=PAGES, commands=commands)
    if script is not None:
        row["cdp"] = script
    with TemporaryDirectory() as root:
        result = subprocess.run([binary, "--integrations"], input=json.dumps(row) + "\n", cwd=root, text=True,
                                capture_output=True, timeout=30, env=dict(HOME=root, TICO_SYNTHETIC=synthetic))
    check(result.returncode == 0, "integration process failed")
    return json.loads(result.stdout)


def command(verb, at_ms=0, profile="bot_1", **args):
    return dict(id=f"{verb}_{at_ms}", verb=verb, profile=profile, at_ms=at_ms, args=args)


def session():
    return [command("read"), command("open", url="https://example.invalid"),
            command("open", profile="../profile", url=URL), command("open", url=URL), command("read"),
            command("click", ref="e1"), command("type", ref="e1"), command("read"), command("type", ref="e1"),
            command("back"), command("teleport"), command("open", profile="bot_2", url=URL),
            dict(command("read"), expires_in=0.1), dict(command("read"), id=""), command("read", at_ms=900000)]


def reads(count):
    return [command("open", url=URL)] + [command("read", at_ms=i) for i in range(1, count)]


def messages(output):
    return [row.get("message") for row in output["results"]]


def dispatch():
    commands = session()
    plain = request(commands)
    check("cdp" not in plain and set(plain) == {"ok", "results", "open"}, "plain reply changed")
    codes = [row.get("code") for row in plain["results"]]
    check(codes == ["session_lost", "site_refused", "invalid_profile", None, None, None, "stale_ref", None, None,
                    None, "invalid_verb", None, "expired", "invalid_id", "session_lost"], "page model results")
    noise = [dict(method="Page.loadEventFired", sessionId="bot_1"), dict(id=9999, result=dict(ok=False)),
             dict(id="1", result=dict(ok=False)), "not json", ""]
    scripts = [dict(), dict(chunk=1), dict(window=4, chunk=7), dict(window=4, reverse=True),
               dict(window=64, reverse=True, chunk=3, noise=noise), dict(window=2, noise=noise)]
    for script in scripts:
        output = request(commands, script)
        check(output["results"] == plain["results"], f"results differ with {script}")
        check(output["open"] == plain["open"], "open pages differ")
        report = output["cdp"]
        check(report["calls"] == report["delivered"] == len(commands), "call count")
        check(report["pending"] == 0 and not report["closed"], "connection state")
        # Three parsed messages in each flush have no waiter.
        window = script.get("window", 1)
        flushes = -(-len(commands) // window)
        check(report["dropped"] == (3 * flushes if "noise" in script else 0), "unclaimed messages")
        if "chunk" not in script:
            check(report["reads"] == flushes, "a whole flush is one read")
    print("PASS synthetic browser dispatch and ordered replies")


def fragments():
    size = 3 << 20
    output = request(reads(2), dict(window=2, chunk=40_000, pad={"1": size}))
    first, second = output["results"]
    check(first == dict(ok=True, page=0, data_bytes=size), "large reply")
    check(second["elements"] == [dict(ref="e1", role="link")], "reply after a large one")
    check(output["cdp"]["reads"] == size // 40_000 + 1, "fragment count")

    # Only an unfinished message counts toward the limit.
    script = dict(limit=1024, noise=["x" * 4096])
    check(messages(request(reads(2), script)) == [None, None], "finished message refused")
    output = request(reads(3), dict(script, chunk=256))
    check(messages(output) == [STOPPED, GONE, GONE], "oversized message")
    check(output["cdp"]["closed"] and output["cdp"]["pending"] == 0 and output["open"] == 0, "oversized close")
    print("PASS synthetic browser fragments and size limit")


def failures():
    long = "é" * 300
    output = request(reads(4), dict(window=4, errors={"2": dict(message=long), "3": dict(code=-32000)}))
    check(messages(output) == [None, long[:200], "CDP error", None], "reported errors")
    check(output["results"][1]["code"] == "browser_call_failed", "failure code")

    # The second reply comes with the third one, after its caller gave up.
    output = request(reads(3), dict(late=[2], timeout_ms=1000))
    check(messages(output) == [None, "Fixture.read did not answer", None], "timeout")
    check(output["results"][2]["elements"], "late reply reached another waiter")
    check(output["cdp"]["dropped"] == 1 and output["cdp"]["pending"] == 0, "late reply")
    print("PASS synthetic browser errors and timeouts")


def shutdown():
    cases = [(1, 2, [None, None, GONE, GONE]), (2, 1, [None, STOPPED, GONE, GONE]),
             (2, 2, [None, None, GONE, GONE]), (4, 0, [STOPPED] * 4), (4, 3, [None] * 3 + [STOPPED])]
    for window, replies, expected in cases:
        output = request(reads(4), dict(window=window, stop_after=replies))
        check(messages(output) == expected, f"shutdown after {replies} with {window} waiting")
        report = output["cdp"]
        check(report["closed"] and report["pending"] == 0 and output["open"] == 0, "closed connection")
        check(report["delivered"] == replies, "partial reply delivered")

    for window in (1, 2):
        output = request(reads(4), dict(window=window, refuse_after=2))
        check(messages(output) == [None, None, GONE, GONE], "refused send")
        report = output["cdp"]
        check(not report["closed"] and report["pending"] == 0, "refused send left a waiter")
        check(output["open"] == 1, "refused send closed the page")
    print("PASS synthetic browser shutdown and refused sends")


def boundaries():
    for script in ([], "on", 1, False):
        check(request(reads(1), script) == dict(ok=False, code="invalid_cdp"), "invalid script")
    check(request(reads(1), {}, synthetic="0")["code"] == "cdp_unavailable", "synthetic gate")
    empty = request([], {})
    check(empty["results"] == [] and empty["open"] == 0 and empty["cdp"]["calls"] == 0, "no commands")
    print("PASS synthetic browser transport boundaries")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    dispatch()
    fragments()
    failures()
    shutdown()
    boundaries()
