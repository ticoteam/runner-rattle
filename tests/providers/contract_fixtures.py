"""Strict stand-ins for signed-out provider CLIs and their status probe.

The supervisor starts these files as managed children. They never look for an
installed CLI, open a connection or read a login. Unlike the scripted fakes in
other tests, they refuse any argument or request outside the declared contract,
as a real command would. Each records what it was given under ROOT/seen.

The contract follows runner-rs/src/cli_contract.rs at c4cf6bd1 (Apache-2.0).
The wording of each refusal is a public CLI message, not captured output.
"""
import json

LABEL = "demo"
PROMPT = "contract check"
CODEX_VERSION = "codex-cli 0.163.0"
CLAUDE_WORDS = "Not logged in · Please run /login"
CODEX_WORDS = "unexpected status 401 Unauthorized: Missing bearer or basic authentication in header"
CHANGED = ("You have since logged out or signed in to another account. "
           "Please log out and sign in again.")
ORDINARY = "Sample provider refusal"

SHARED = r'''
import json, sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
plan = json.loads((root / "contract.json").read_text())

def record(name, value):
    with (root / "seen" / name).open("a") as log:
        log.write(json.dumps(value) + "\n")

def emit(**data):
    print(json.dumps(data), flush=True)

def refuse(reason):
    record("refused", reason)
    print("error: " + reason, file=sys.stderr, flush=True)
    sys.exit(1)
'''

# The signed-out answers a status check reads. The probe is Rattle's own typed
# fixture protocol, so the raw CLI fields travel beside its fixed labels. Its
# general label stays "unknown": only the typed answer may say signed out.
TOOL = SHARED + r'''
record("probe", sys.argv[1:])
if len(sys.argv) != 4 or sys.argv[1] != "probe" or sys.argv[3] != "demo":
    refuse("unexpected probe arguments")
kind = sys.argv[2]
reply = dict(synthetic=True, installed=True, authenticated="unknown", version=plan["versions"][kind])
if kind == "claude":
    reply.update(loggedIn=False, authMethod="none")
elif kind == "codex":
    reply["account_read"] = dict(result=dict(account=None, requiresOpenaiAuth=True))
else:
    refuse("unexpected runtime")
emit(**reply)
'''

CLAUDE = SHARED + r'''
args = sys.argv[1:]
record("claude", args)
switches = {"-p", "--replay-user-messages", "--verbose", "--include-partial-messages", "--strict-mcp-config"}
options = {"--input-format", "--output-format", "--setting-sources", "--permission-mode",
           "--disallowedTools", "--settings", "--session-id", "--model"}
# An older release refuses a flag it does not have yet.
for flag, patch in (("--effort", 38), ("--name", 76), ("--thinking-display", 94)):
    if plan["claude_patch"] >= patch:
        options.add(flag)
given, rest = {}, iter(args)
for flag in rest:
    if flag in given:
        refuse("repeated option " + flag)
    if flag in switches:
        given[flag] = True
    elif flag in options:
        given[flag] = next(rest, None)
        if given[flag] is None:
            refuse("missing value for " + flag)
    else:
        refuse("unknown option " + flag)
if any(given.get(key) != "stream-json" for key in ("--input-format", "--output-format")):
    refuse("expected stream-json")

line = sys.stdin.readline()
request = json.loads(line)
record("claude-input", request)
session = given["--session-id"]
emit(type="system", subtype="init", session_id=session, tools=[])
emit(type="user", isReplay=True, uuid=request["uuid"], session_id=session, message=request["message"])
text = plan["text"]
if plan["typed"]:
    emit(type="assistant", error="authentication_failed", session_id=session, message=dict(
        id="refusal", model="<synthetic>", role="assistant", content=[dict(type="text", text=text)]))
emit(type="result", subtype="success", is_error=True, result=text, session_id=session)
for line in sys.stdin:
    record("claude-input", json.loads(line))
sys.exit(1)
'''

CODEX = SHARED + r'''
record("codex", sys.argv[1:])
if sys.argv[1:] != ["app-server"]:
    refuse("unexpected app-server arguments")
order = ["initialize", "initialized", "thread/start", "turn/start"]
position = 0
for line in sys.stdin:
    frame = json.loads(line)
    record("codex-input", frame)
    method = frame.get("method")
    if position == len(order) or method != order[position]:
        refuse("request out of order")
    position += 1
    if method == "initialized":
        if "id" in frame:
            refuse("initialized is a notification")
        continue
    key = frame["id"]
    if method == "initialize":
        emit(id=key, result=dict(userAgent="fixture/" + plan["versions"]["codex"].split()[-1]))
    elif method == "thread/start":
        emit(id=key, result=dict(thread=dict(id="contract-thread")))
    else:
        if frame["params"]["threadId"] != "contract-thread":
            refuse("wrong thread")
        emit(id=key, result=dict(turn=dict(id="contract-turn")))
        emit(method="turn/started", params=dict(threadId="contract-thread", turn=dict(id="contract-turn")))
        scope = dict(threadId="contract-thread", turnId="contract-turn")
        if plan["retry"]:
            emit(method="error", params=dict(scope, error=plan["error"], willRetry=True))
        if plan["ending"] == "error":
            emit(method="error", params=dict(scope, error=plan["error"], willRetry=False))
        else:
            turn = dict(id="contract-turn", status="failed", error=plan["error"])
            emit(method="turn/completed", params=dict(threadId="contract-thread", turn=turn))
'''


def install(root, claude_version, claude_patch, **plan):
    """Write the children and the one answer each will give in this run."""
    (root / "fake").mkdir()
    (root / "seen").mkdir()
    for name, source in (("tool", TOOL), ("claude", CLAUDE), ("codex", CODEX)):
        (root / "fake" / (name + ".py")).write_text(source)
    row = dict(text="", typed=False, error=None, ending="error", retry=False)
    row.update(plan, claude_patch=claude_patch, versions=dict(claude=claude_version, codex=CODEX_VERSION))
    (root / "contract.json").write_text(json.dumps(row))


def seen(root, name):
    path = root / "seen" / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
