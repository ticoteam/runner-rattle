"""CLI compatibility of managed launches against strict signed-out fakes.

Synthetic counterparts of the ignored real-CLI checks in cli_contract.rs at
c4cf6bd1, lines 331, 377, 451, 493, 863 and 1003. Every case is a full managed
run with a loopback hub. It says what Rattle sends and how it reads a refusal,
never whether a currently released CLI still behaves this way.
"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import uuid

import contract_fixtures as fixtures
from wire import validate_completion, validate_events, validate_start

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from fixture_http import Fixture, ReplyHandler

CURRENT = ("2.1.354 (Claude Code)", 354)
# Printed version, then the release whose flags the fake accepts. The last two
# name no release of Claude Code itself, so only baseline flags may be sent.
VERSIONS = {
    "current": CURRENT,
    "wrapped": ("wrapper 3.0.1 2.1.94-rc.1 (Claude Code)", 94),
    "before-display": ("2.1.93 (Claude Code)", 93),
    "before-name": ("2.1.75 (Claude Code)", 75),
    "before-effort": ("2.1.37 (Claude Code)", 37),
    "prefixed": ("v2.1.354 (Claude Code)", 0),
    "foreign": ("wrapper 2.1.999", 0),
}
DROPPED = dict(responseStreamDisconnected=dict(httpStatusCode=401))
# The refusal the fake app server gives, then whether it asks for a sign-in.
CODEX = {
    "typed": (dict(error=dict(message=fixtures.CODEX_WORDS, codexErrorInfo="unauthorized")), True),
    "completed": (dict(error=dict(message=fixtures.CODEX_WORDS, codexErrorInfo=DROPPED), ending="completed"), True),
    "retried": (dict(error=dict(message=fixtures.CODEX_WORDS, codexErrorInfo=DROPPED), retry=True), True),
    "words": (dict(error=dict(message=fixtures.CODEX_WORDS, codexErrorInfo="other")), True),
    "changed": (dict(error=dict(message=fixtures.CHANGED, codexErrorInfo="unauthorized")), False),
    "ordinary": (dict(error=dict(message=fixtures.ORDINARY, codexErrorInfo="other")), False),
}


def same(actual, expected, what):
    if actual != expected:
        raise AssertionError(f"{what}: {actual!r}, expected {expected!r}")


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([] if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        hub = self.server
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        action = self.path.split("/")[-1]
        if action == "heartbeat":
            hub.runtimes = row["readiness"]["runtimes"]
            # Both status checks must have settled before a turn is offered.
            if all(hub.runtimes[name].get("version") == version for name, version in hub.versions.items()):
                hub.checked.set()
            return self.reply(dict(subscription_accounts=True, turns_at_once=1))
        if action == "claim" and hub.checked.is_set() and not hub.sent:
            hub.sent, hub.settled = True, hub.runtimes
            return self.reply(dict(attempt=hub.attempt))
        if action == "events":
            validate_events(row)
            return self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        if action == "started":
            hub.starts.append(row)
        elif action == "complete":
            hub.ends.append(row)
            self.reply({})
            return hub.done.set()
        self.reply({})


def managed(binary, runtime, case, version=CURRENT, **plan):
    """Run one turn, then return the hub's rows and what each fake received."""
    config = dict(runtime=runtime)
    if runtime == "claude":
        config.update(model="claude-sonnet-4-6", reasoning_effort="high")
    with TemporaryDirectory(prefix="runner-rattle-contract-", dir="/tmp") as tmp, \
            Fixture(("127.0.0.1", 0), Hub) as hub:
        root = Path(tmp)
        fixtures.install(root, *version, **plan)
        hub.versions = dict(claude=version[0], codex=fixtures.CODEX_VERSION)
        hub.attempt = dict(id="contract", bot="demo", prompt=fixtures.PROMPT, config=config,
                           lease_seconds=60, run_failure=True, synthetic_verification=True)
        hub.sent, hub.starts, hub.ends, hub.runtimes, hub.settled = False, [], [], {}, {}
        hub.checked, hub.done = Event(), Event()
        (root / "runner.json").write_text(json.dumps(dict(
            url=f"http://127.0.0.1:{hub.server_port}", runner_id="contract", capacity=1,
            synthetic_accounts=True, fixture_epoch_s=1760000000,
            runtimes={name: dict(probe=fixtures.LABEL) for name in ("claude", "codex")})))
        args = [sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"]
        with hub.run(args, f"contract {runtime} {case}"):
            if not hub.checked.wait(25):
                raise AssertionError(f"status checks did not settle, refused {fixtures.seen(root, 'refused')}")
            if not hub.done.wait(30):
                raise AssertionError(f"turn did not end, refused {fixtures.seen(root, 'refused')}")
        same(fixtures.seen(root, "refused"), [], "arguments refused by the fake")
        same((len(hub.starts), len(hub.ends)), (1, 1), "one start and one completion")
        validate_start(hub.starts[0])
        validate_completion(hub.ends[0])
        same(hub.ends[0]["outcome"], "failed", "signed-out outcome")
        names = ("probe", "claude", "claude-input", "codex", "codex-input")
        return hub.starts[0], hub.ends[0], hub.settled, {name: fixtures.seen(root, name) for name in names}


def status(settled, received, version):
    """Lines 331 and 493: readable versions, and the typed signed-out answers."""
    for name, printed in (("claude", version), ("codex", fixtures.CODEX_VERSION)):
        row = settled[name]
        same((row["installed"], row["version"]), (True, printed), name + " version")
        same(row["authenticated"], "missing", name + " signed-out status")
        same("account" in row, False, name + " account while signed out")
    # A rejected turn may ask again. No signed-out CLI is asked for its models.
    wanted = {("probe", name, fixtures.LABEL) for name in ("claude", "codex")}
    same({tuple(args) for args in received["probe"]}, wanted, "status arguments")


def refusal(end, runtime, rejected):
    expected = dict(runtime=runtime, reason="Account verification required") if rejected else None
    same(end.get("auth_rejected"), expected, "sign-in request")
    same(end.get("limited", False), False, "refusal read as a limit")


def claude(binary, case, version=CURRENT, text=fixtures.CLAUDE_WORDS, typed=True, rejected=True):
    """Lines 377 and 863: the whole command line, then its refused turn."""
    start, end, settled, received = managed(binary, "claude", case, version, text=text, typed=typed)
    status(settled, received, version[0])
    args, = received["claude"]
    session = args[-1]
    same(str(uuid.UUID(session)), session, "session id")
    same(start["thread_id"], session, "announced thread")
    expected = ["-p", "--input-format", "stream-json", "--replay-user-messages", "--output-format", "stream-json",
                "--verbose", "--include-partial-messages", "--setting-sources", "project,local",
                "--strict-mcp-config", "--permission-mode", "bypassPermissions",
                "--disallowedTools", "AskUserQuestion", "--model", "claude-sonnet-4-6"]
    patch = version[1]
    if patch >= 38:
        expected += ["--effort", "high"]
    if patch >= 94:
        expected += ["--thinking-display", "summarized"]
    settings = args[args.index("--settings") + 1]
    same(json.loads(settings), dict(showThinkingSummaries=True), "settings")
    expected += ["--settings", settings]
    if patch >= 76:
        expected += ["--name", "Tico demo"]
    same(args, expected + ["--session-id", session], "Claude arguments")
    request, = received["claude-input"]
    same(set(request), {"type", "uuid", "message"}, "input fields")
    same(str(uuid.UUID(request["uuid"])), request["uuid"], "input id")
    same((request["type"], request["message"]),
         ("user", dict(role="user", content=[dict(type="text", text=fixtures.PROMPT)])), "input message")
    same(received["codex"], [], "other provider launched")
    refusal(end, "claude", rejected)
    failure = end["failure"]
    if rejected:
        same((failure["kind"], failure["code"], failure["retryable"]),
             ("permission_error", "authentication_failed", False), "typed refusal")
    else:
        same(failure["kind"], "provider_error", "ordinary failure")


def codex(binary, case):
    """Lines 451 and 1003: app-server, its handshake, then its refused turn."""
    plan, rejected = CODEX[case]
    start, end, settled, received = managed(binary, "codex", case, **plan)
    status(settled, received, CURRENT[0])
    same(received["codex"], [["app-server"]], "Codex arguments")
    same(received["claude"], [], "other provider launched")
    same(start["thread_id"], "contract-thread", "announced thread")
    frames = received["codex-input"]
    same([frame["method"] for frame in frames],
         ["initialize", "initialized", "thread/start", "turn/start"], "app-server requests")
    hello, ready, thread, turn = frames
    same(hello["params"], dict(
        clientInfo=dict(name="tico-keeper", title="Tico keeper", version="0.1"),
        capabilities=dict(experimentalApi=True, optOutNotificationMethods=["turn/diff/updated"])), "client")
    same("id" in ready, False, "initialized notification id")
    same(len({frame["id"] for frame in (hello, thread, turn)}), 3, "distinct request ids")
    same(thread["params"]["sandbox"], "danger-full-access", "thread sandbox")
    same(turn["params"]["sandboxPolicy"], dict(type="dangerFullAccess"), "turn sandbox")
    for frame in (thread, turn):
        same(set(frame["params"]["approvalPolicy"]), {"granular"}, "approval policy")
    same(turn["params"]["threadId"], "contract-thread", "turn thread")
    same(turn["params"]["input"], [dict(type="text", text=fixtures.PROMPT)], "turn input")
    refusal(end, "codex", rejected)
    failure = end.get("failure") or {}
    if case in ("typed", "completed", "retried"):
        same((failure.get("kind"), failure.get("code")), ("permission_error", "api_error_401"), "typed refusal")
    elif not rejected:
        same(failure.get("code") == "api_error_401", False, "refusal without a rejected login")


def main(program):
    binary = Path(program).resolve()
    cases = [("claude/version/" + name, claude, dict(version=version)) for name, version in VERSIONS.items()]
    # The result line alone must be enough, as cli_contract.rs:863 reads only it.
    cases += [("claude/words", claude, dict(typed=False)),
              ("claude/ordinary", claude, dict(text=fixtures.ORDINARY, typed=False, rejected=False))]
    cases += [("codex/" + name, codex, {}) for name in CODEX]
    failures = 0
    for label, test, options in cases:
        try:
            test(binary, label.rsplit("/", 1)[-1], **options)
        except Exception as error:
            failures += 1
            print("FAIL contract/" + label, type(error).__name__, error, flush=True)
        else:
            print("PASS contract/" + label, flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
