"""Synthetic prompt reuse. The test log contains only fixed labels."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from wire import validate_completion

ROOT = Path(__file__).resolve().parents[2]
CASES = ("first", "again", "moved", "retired", "boundary", "fresh", "changed",
         "near", "unknown", "older", "lost", "afterlost", "shortagain", "failed",
         "command", "afterfailed", "pi-first", "pi-again", "pi-large", "pi-shrunk",
         "pi-reset", "pi-unknown", "pi-still", "modern", "legacy",
         "declined", "postfailed", "silentexit", "silentroot", "silentquota", "answered",
         "coststart", "costagain", "taskfirst", "tasklost", "taskagain")
CLOUD = ("cloudfirst", "cloudagain")
CODEX = ("modern", "legacy", "declined", "postfailed")
FIXTURE = r'''
import json, sys, os

def send(**fields):
    print(json.dumps(fields), flush=True)

def read():
    return json.loads(sys.stdin.readline())

case = os.environ["TICO_FIXTURE_CASE"]
if case in ("silentexit", "silentroot", "silentquota", "answered"):
    read()
    print("fixture-private-stderr", file=sys.stderr)
    if case in ("silentroot", "answered"):
        print("--dangerously-skip-permissions cannot be used with root/sudo privileges for security reasons",
              file=sys.stderr)
    if case == "silentquota":
        print("tico-runner --reap: could not open status file fixture-private-stderr: Disk quota exceeded (os error 122)",
              file=sys.stderr)
    if case == "answered":
        send(type="result", result="ok")
    sys.exit(2 if case == "silentquota" else 1)
if case in ("coststart", "costagain"):
    from pathlib import Path
    read()
    cost = 1.5 if case == "coststart" else 1.75
    cumulative = 1000 if case == "coststart" else 1005
    usage = dict(sample=dict(inputTokens=cumulative))
    if case == "coststart":
        doc = Path(os.environ["HOME"]) / "state-reuse" / "fixture-claude-cost-demo.ndjson"
        doc.write_text(json.dumps(dict(type="cost-state", totalCostUSD=cost, modelUsage=usage)))
        doc.chmod(0o600)
    else:
        assert sys.argv[sys.argv.index("--resume") + 1] == "cost-demo"
    send(type="system", subtype="init", session_id="cost-demo")
    send(type="result", result="ok", total_cost_usd=cost, modelUsage=usage,
         usage=dict(input_tokens=1000 if case == "coststart" else 5))
    sys.stdin.read()
    sys.exit(0)
if case in ("modern", "legacy", "declined", "postfailed"):
    version = "0.172.0" if case == "modern" else "0.170.0"
    send(id=read()["id"], result=dict(userAgent="tico-keeper/" + version))
    assert read()["method"] == "initialized"
    send(id=read()["id"], result=dict(thread=dict(id="demo")))
    request = read()
    data = request["params"]
    question = data["input"][0]["text"]
    fixed = "".join(item["value"] for item in data.get("additionalContext", {}).values())
    assert ("an AI teammate at" in fixed) == (case == "modern")
    assert ("an AI teammate at" in question) == (case != "modern")
    for label in ("Example", "pipeline-data", "body-" + case, "header-" + case, "balance-data"):
        assert label in question and label not in fixed
    if case == "declined":
        send(id=request["id"], error=dict(message="synthetic prompt declined"))
        sys.stdin.read()
        sys.exit(0)
    send(id=request["id"], result=dict(turn=dict(id="one")))
    send(method="turn/started", params=dict(threadId="demo", turn=dict(id="one")))
    turn = dict(id="one", status="completed")
    if case == "postfailed":
        turn.update(status="failed", error=dict(message="synthetic failure"))
    send(method="turn/completed", params=dict(threadId="demo", turn=turn))
    sys.stdin.read()
    sys.exit(0)
pi = case.startswith("pi-")
session = "stored-pi" if pi else "stored-claude"
msg = read()["message"]
text = msg if pi else msg["content"][0]["text"]
if case.startswith("task"):
    assert "memory/" not in text and "state.md" not in text
    assert text.endswith("header-" + case)
    resumed = "--resume" in sys.argv
    assert sys.argv[sys.argv.index("--resume" if resumed else "--session-id") + 1] == "stateless-thread"
    if case == "tasklost" and resumed:
        send(type="result", is_error=True, errors=["No conversation found with session ID: stateless-thread"])
        sys.exit(1)
    assert resumed == (case == "taskagain")
    assert ("Read the task's chat before acting" in text) == (case == "tasklost")
    if case == "tasklost":
        assert "task checkpoint" in text and "task-progress" in text
    send(type="system", subtype="init", session_id="stateless-thread")
    send(type="result", result="ok")
    sys.stdin.read()
    sys.exit(0)
if case.startswith("cloud"):
    again = case == "cloudagain"
    if again:
        assert sys.argv[sys.argv.index("--resume") + 1] == "cloud-demo"
        assert text.startswith("The standing context of this conversation is unchanged")
        assert "Assigned task job: Example (unchanged since your last turn" in text
    else:
        assert "Assigned task:" in text and "updated_at" in text
    assert os.getcwd().endswith("/projects/sessions/bot-bot-cloud/job")
    for label in ("dedicated Linux cloud machine", "Every branch reads and writes", "rattle-session/bot-cloud/job",
                  "systemd-run", "Plain English in chat", "This fixture has no remote"):
        assert (label in text) != again
    assert "it diverged" not in text and "tico-session/job" not in text and "origin/main" not in text
    assert "committed for you when the turn ends" not in text
    assert "You are bot-cloud, an AI teammate" in text and "This turn's run is " + case in text
    assert text.endswith("header-" + case)
    send(type="system", subtype="init", session_id="cloud-demo")
    send(type="result", result="ok", usage=dict(input_tokens=1000, output_tokens=1))
    sys.stdin.read()
    sys.exit(0)
if case == "lost":
    if "--resume" in sys.argv:
        assert "pipeline-data" not in text and "repo-rules" not in text
        assert "standing context of this conversation is unchanged" in text
        assert "own-history" not in text and "other-history" in text
        send(type="result", is_error=True, errors=["No conversation found with session ID: stored-claude"])
        sys.exit(1)
    assert sys.argv[sys.argv.index("--session-id") + 1] == session
    assert "New session: your previous session here was not on this computer" in text
    assert "own-history" in text and "other-history" in text and "old-history" not in text
    assert "checkpoint-replay" in text
    assert "Read the task's chat and memory/ before acting" in text
    assert text.index("body-lost") < text.index("New session:") < text.index("header-lost")
if case == "command":
    assert text == "/context"
    send(type="system", subtype="init", session_id=session)
    send(type="result", result="ok")
    sys.stdin.read()
    sys.exit(0)
if not pi:
    send(type="system", subtype="init", session_id=session)
else:
    send(type="session", id=session)
short = case in ("again", "moved", "retired", "boundary", "older", "shortagain", "failed",
                 "pi-again", "pi-shrunk", "pi-still")
assert ("standing context of this conversation is unchanged" in text) == short
assert ("pipeline-data" not in text) == (short or case == "changed")
assert ("task show job" in text) == (short or case == "changed")
assert ("stage-data" in text) == (case == "first" or (pi and not short))
assert ("new-stage" in text) == (case == "moved")
assert ("stage notes you were given" in text) == (case == "retired")
assert ("repo-rules" not in text) == (short or case == "changed")
assert text.endswith("header-" + case) and "body-" + case in text
if case == "boundary":
    for _ in range(2):
        send(type="system", subtype="compact_boundary", session_id=session)
        replay = read()
        assert replay["priority"] == "next"
        send(type="user", isReplay=True, uuid=replay["uuid"])
        again = replay["message"]["content"][0]["text"]
        assert "repo-rules" in again and "pipeline-data" in again and "body-" not in again

tokens = 170000 if case == "changed" else 0 if case == "near" else 1000
if case == "failed":
    send(type="result", is_error=True, result="synthetic failure")
elif pi:
    usage = dict(input=tokens, output=1)
    if case == "pi-again":
        usage.update(cacheRead=140000, cacheWrite=12000)
    if case == "pi-large":
        send(type="message_end", message=dict(role="assistant", content="earlier", usage=dict(input=170000)))
    if case == "pi-shrunk":
        send(type="compaction_end", reason="threshold", result=dict(tokensBefore=180000))
        send(type="compaction_end", reason="threshold", aborted=True)
    if case == "pi-reset":
        usage = None
        send(type="message_update", usage=dict(input=3000))
    if case == "pi-unknown":
        send(type="compaction_end", reason="threshold", errorMessage="Summary unavailable")
    send(type="message_end", message=dict(role="assistant", content="ok", usage=usage))
    if case == "pi-large":
        send(type="message_update", usage=dict(input=170000))
    send(type="agent_settled")
else:
    send(type="result", result="ok", usage=dict(input_tokens=tokens, output_tokens=1 if tokens else 0))
sys.stdin.read()
'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value):
        raw = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server = self.server
        if self.path.endswith("/claim"):
            if server.index == len(server.cases) or server.index != len(server.done):
                self.reply({})
                return
            i = server.index
            case = server.cases[i]
            server.index += 1
            runtime = "pi" if case.startswith("pi-") else "claude"
            if case in CODEX:
                runtime = "codex"
            notes = dict(pipeline="pipeline-data")
            if case in ("first", "again") or runtime == "pi":
                notes["stage"] = "stage-data"
            elif case == "moved":
                notes["stage"] = "new-stage"
            claim = dict(id=case, bot="bot-" + runtime, config=dict(runtime=runtime),
                         run_notes=case != "older", lease_seconds=90, pipeline_notes=notes,
                         fixture_environment=dict(TICO_FIXTURE_CASE=case),
                         fixture_guidance="rev-one" if i < 6 else "rev-two",
                         _repo_rules="repo-rules", run_header="header-" + case, finance=dict(lines=["balance-data"]),
                         message=dict(id="m-" + case, from_actor="human:tester", body="body-" + case),
                         conversation=dict(id="room", kind="task"), task=dict(id="job", title="Example"))
            if runtime == "claude":
                claim.update(synthetic_subscription=dict(synthetic=True, kind="claude_token", runtime=runtime,
                             id="plan-a" if i < CASES.index("lost") else "plan-b", revision=1))
            if case == "lost":
                claim["task"].update(checkpoint="checkpoint-replay")
                claim.update(run_session=True, history=[
                    dict(id="m-older", from_actor="human:tester", body="old-history"),
                    dict(id="own", from_actor="bot:bot-claude", same_session=True, body="own-history"),
                    dict(id="other", from_actor="human:tester", body="other-history"),
                ])
            if case == "command":
                claim["message"].update(body="/context", refs=dict(command="context"))
            if case.startswith("silent") or case == "answered":
                claim["bot"] = "bot-" + case
            if case.startswith("cost"):
                claim.update(bot="bot-cost", thread_id="cost-demo", run_notes=False, run_timings=True)
                claim["config"]["synthetic_claude_transcript"] = True
            if case.startswith("task"):
                claim.update(bot="stateless", thread_id="stateless-thread", run_notes=False, run_session=True)
                claim["config"].update(stateless=True, session="task")
                claim["task"].update(checkpoint="task-progress")
            if case.startswith("cloud"):
                claim.update(bot="bot-cloud", thread_id="cloud-demo", run_notes=False,
                             _cloud_machine=dict(systemd=False),
                             _session=dict(path="projects/bot-cloud-job", branch="tico-session/job",
                                           upstream="origin/main"))
                claim["config"]["shared"] = True
                claim["task"].update(updated_at=case, stale_asked_at=case)
                if case == "cloudagain":
                    claim["branch_sync_problem"] = "it diverged"
            self.reply(dict(attempt=claim))
        elif self.path.endswith("/events"):
            server.events.setdefault(self.path.split("/")[-2], []).extend(data["events"])
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/complete"):
            server.done[self.path.split("/")[-2]] = data
            self.reply({})
            if len(server.done) == len(server.cases):
                server.end.set()
        elif self.path.endswith("/heartbeat"):
            self.reply(dict(turns_at_once=1))
        else:
            self.reply({})


def check(value, label):
    if not value:
        raise AssertionError(label)


def shows(text, given=(), absent=()):
    for label in given:
        check(label in text, "missing prompt text: " + label)
    for label in absent:
        check(label not in text, "unexpected prompt text: " + label)


def rendered(binary):
    """Exact claims through --turn, with no hub, provider or saved session."""
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as home:
        def prompt(claim, **changes):
            line = json.dumps(dict(op="prompt", attempt=dict(claim, **changes)), ensure_ascii=False)
            result = subprocess.run([binary, "--turn"], input=line + "\n", text=True, cwd=home,
                                    capture_output=True, timeout=10, env=dict(HOME=home))
            check(result.returncode == 0, "prompt process")
            return json.loads(result.stdout)

        own_posts(prompt)
        pages(prompt)
        checkouts(prompt)
        machines(prompt)


def own_posts(prompt):
    # pinned prompt.rs:1175 and 1213
    def post(name, body, actor="bot:assistant", **fields):
        return dict(id=name, from_actor=actor, body=body, **dict(dict(refs={}), **fields))

    now = post("p7", "Which reminder was that?", "human:lee", refs=dict(assistant=True))
    base = dict(id="turn", bot="assistant", after="p1", resumed=True, message=now,
                conversation=dict(id="room", kind="chat", scope="personal", owner_actor="human:lee"))
    first = post("p1", "Watch the calendar", "human:lee")
    rows = [first, post("p2", "Watching it now", refs=dict(run=dict(attempt_id="t0"))),
            post("p3", "Filed the outline", refs=dict(by_run="t0")),
            post("p4", "Reminder from a schedule", refs=dict(automation="s1", automation_run="r1")),
            post("p5", "Relayed answer", refs=dict(quiet=True)),
            post("p6", "Scheduled digest", refs=dict(automation="s1", by_run="t9")), now]
    outside = ["bot:assistant [p4]: Reminder from a schedule", "bot:assistant [p5]: Relayed answer",
               "bot:assistant [p6]: Scheduled digest"]
    shows(prompt(base, history=rows), outside, ["Watching it now", "Filed the outline", "Watch the calendar"])
    shows(prompt(base, history=rows, resumed=False, _replaced=True),
          outside + ["bot:assistant [p2]: Watching it now", "[p3]: Filed the outline"], ["Watch the calendar"])

    # An explicit answer from the hub wins over the references in both directions.
    morning = dict(refs=dict(morning="2026-11-06", by_run="t8"))
    parked = dict(refs=dict(quiet=True, by_run="t0"))
    rows = [first, post("p2", "Morning summary", same_session=False, **morning),
            post("p3", "Parked on a reply", same_session=True, **parked),
            post("p4", "Plain words", same_session=True),
            post("p5", "Other session", same_session=False, refs=dict(run="t7")), now]
    shows(prompt(base, history=rows), ["[p2]: Morning summary", "[p5]: Other session"],
          ["Parked on a reply", "Plain words"])
    for missing in ({}, dict(same_session=None)):
        older = [{k: v for k, v in row.items() if k != "same_session"} | missing for row in rows]
        shows(prompt(base, history=older), ["[p2]: Morning summary", "[p4]: Plain words"],
              ["Parked on a reply", "Other session"])
    print("PASS prompt posts made outside the session")


def pages(prompt):
    # pinned prompt.rs:1319 and 2087
    header = "Header for this run:\nCard: Outline, version 3."
    ask = dict(id="ask", from_actor="human:lee", body="Turn the outline into a page", refs=dict(assistant=True))
    claim = dict(id="page-run", bot="assistant", config=dict(session="bot", shared=True), message=ask, history=[ask],
                 conversation=dict(id="private-room", kind="chat", scope="personal", owner_actor="human:lee"),
                 make_page=dict(task=dict(id="outline", title="Outline")),
                 learned=dict(personal=["preference-label"], company=dict(vision="vision-label")),
                 _session=dict(path="projects/x", branch="tico-session/x", upstream="origin/main"),
                 _cloud_machine=dict(systemd=True), branch_sync_problem="it diverged",
                 repo_sync_problem="repository-problem-label",
                 _proxied_tools=[dict(name="demo", env="DEMO_KEY", url_env="DEMO_URL")])
    bare = prompt(claim)
    shows(bare, ["scratch directory", "tico page publish", "normal rights", "preference-label", "$DEMO_URL/<path>"],
          ["tico conversation", "tico thread", "Read AGENT", "This turn's run is", "privately assisting",
           "tico-session/x", "cloud machine", "it diverged", "repository-problem-label", "Every branch"])
    text = prompt(claim, run_header=header)
    check(text == bare + "\n\n" + header, "page header moved another line")
    check(text.index("Make a page for task outline") < text.index("Current message from") < text.index(header),
          "page order")
    noted = prompt(claim, run_header=header, session_notice="notice-label")
    check(noted == bare + "\n\nnotice-label\n\n" + header, "page header is last after a notice")
    print("PASS prompt page scratch rights, proxied tools and tail")


def checkouts(prompt):
    # pinned prompt.rs:2261, 2329 and the sync line of 2212
    claim = dict(id="run-one", bot="ops", conversation=dict(id="room", kind="task"), config=dict(runtime="claude"),
                 message=dict(id="ask", from_actor="human:lee", body="Read the terms"),
                 task=dict(id="job", title="Terms", requester="human:lee", checkpoint="Read once"),
                 _session=dict(path="projects/bot-ops-job", branch="tico-session/job", upstream="origin/main"))
    kept = "committed for you when the turn ends"
    manuals = ["Read AGENT", "state.md", "memory/learnings.md", "working rule", "Use the tico CLI",
               "Never wait inside a command", "HUB_DIR", "Download attached file IDs", "A task owner marks work done"]
    shows(prompt(claim), ["You are ops", "This turn's run is run-one", "`Tico-Run: run-one`",
          "tico conversation show room", "`projects/bot-ops-job` on branch `tico-session/job`",
          "sends to `origin/main`", kept], manuals + ["Every branch", "could not sync"])
    for runtime in ("", "codex", "pi"):
        shows(prompt(claim, config=dict(runtime=runtime)), absent=["Read AGENTS.md first"])
    shows(prompt(claim, config=dict(runtime="antigravity")), ["Read AGENTS.md first"])

    shows(prompt(claim, config=dict(stateless=True)), ["This turn's run is run-one", "tico-session/job"],
          manuals + ["memory/ or knowledge/", kept, "Tico-Run"])
    failed = dict(branch_sync_problem="it diverged", repo_sync_problem="repository-problem-label")
    shows(prompt(claim, **failed), ["repository-problem-label",
          "could not sync before this turn (it diverged): commit or keep"], ["original repository"])
    lessons = ["Every branch reads and writes", "Save only lessons", "keeping both sides' lessons",
               "reading AGENTS.md and memory"]
    original = "could not sync with the original repository (it diverged)"
    own = ["before this turn (it diverged)", "repository-problem-label"]
    shows(prompt(claim, config=dict(stateless=True, shared=True), **failed), [original, "before doing the work"],
          lessons + own)
    text = prompt(claim, config=dict(shared_from="origin-bot"), **failed)
    shows(text, lessons + [original, "You run as `ops`, a branch of `origin-bot`"], own)
    check(text.index("Every branch") < text.index(original) < text.index("You are ops"), "shared lines come first")
    shows(prompt(claim, config=dict(memory_pass=True)), ["nightly memory tidy pass", "Do not commit or push"],
          [kept, "Commit here"])
    print("PASS prompt checkout, shared branch, stateless and memory pass facts")


def machines(prompt):
    # pinned prompt.rs:2379. The supervised cloud claims cover the session half.
    claim = dict(id="run", bot="ops", conversation=dict(id="room", kind="task"), config=dict(runtime="claude"),
                 message=dict(id="ask", from_actor="human:lee", body="Build"), task=dict(id="job", title="Build"))
    shows(prompt(claim), absent=["cloud machine", "sudo"])
    shows(prompt(claim, _cloud_machine=dict(systemd=True)), ["dedicated Linux cloud machine",
          "`sudo` needs no password", "sudo apt-get install -y <package>", "systemd-run --user"])
    shows(prompt(claim, _cloud_machine=dict(systemd=False)),
          ["dedicated Linux cloud machine", "sudo apt-get install -y <package>"],
          ["`sudo` needs no password", "systemd-run"])
    print("PASS prompt cloud machine guidance")


def run(root, binary, hub):
    (root / "fake").mkdir()
    for provider in ("pi", "claude", "codex"):
        (root / "fake" / (provider + ".py")).write_text(FIXTURE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="reuse", capacity=1,
               projects_dir="projects", token="synthetic", keep_warm=False)
    if hub.cases == CLOUD:
        sys.path.insert(0, str(ROOT / "tests/worktrees"))
        from lanes import git
        repo = root / "projects/bot-bot-cloud"
        repo.mkdir(parents=True)
        (repo / "AGENT.md").write_text("Fixed generated instructions\n")
        git(root, repo.name, "init", "-q", "-b", "main")
        git(root, repo.name, "add", "AGENT.md")
        git(root, repo.name, "commit", "-qm", "instructions")
        folder = root / "cloud-fixture"
        folder.mkdir(mode=0o700)
        marker = folder / "cloud-machine.json"
        marker.write_text(json.dumps(dict(user="fixture")))
        marker.chmod(0o600)
        cfg.update(synthetic_session_checkouts=True, repos={"bot-cloud": "projects/bot-bot-cloud"},
                   synthetic_machine=dict(owner=os.getuid(), user="fixture", systemd=True))
    (root / "runner.json").write_text(json.dumps(cfg))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        check(hub.end.wait(50), f"prompt reuse blocked at case {hub.index}")
        child.terminate()
        check(child.wait(timeout=10) == 0, "prompt shutdown")
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    for case in hub.cases:
        row = hub.done[case]
        validate_completion(row)
        if case in ("failed", "declined", "postfailed", "answered") or case.startswith("silent"):
            check(row["outcome"] == "failed", "failure outcome " + case)
        else:
            check(row["outcome"] == "completed" and (case in CODEX or row["text"] == "ok"),
                  "prompt content " + case)
        if case == "lost":
            check(row["session"]["why"] == "not_found", "missing session replacement")
        if case.startswith("task"):
            reason = {"taskfirst": "none_saved", "tasklost": "not_found", "taskagain": None}[case]
            check(row["session"]["why"] == reason, "task session reason " + case)
            check(row["session"]["kind"] == ("resumed" if case == "taskagain" else "new"),
                  "task session kind " + case)
        events = hub.events.get(case, [])
        check("fixture-private-stderr" not in json.dumps([events, row]), "private stderr in event")
        if case == "answered":
            error, = [e["payload"] for e in events if e["kind"] == "error"]
            check(error["error"] == "ok" and "exit_code" not in error and not error.get("process_exit"),
                  "answered result supersedes startup warning")
            check(not any(e["kind"] == "message" and e["payload"].get("final") for e in events),
                  "answered failure has no final message")
        if case.startswith("silent"):
            errors = [e["payload"] for e in events if e["kind"] == "error"]
            expected_reason = {"silentexit": "exit code 1", "silentroot": "user other than root",
                               "silentquota": "Disk quota exceeded"}[case]
            check(len(errors) == 1 and expected_reason in errors[0]["error"], "startup reason " + case)
            check(not row.get("limited") and not errors[0]["limit"], "local startup treated as quota")
        if case.startswith("cost"):
            prices = [e["payload"]["cost_usd"] for e in events if e["kind"] == "tokens"]
            check(prices == ([1.5] if case == "coststart" else [0.25]), "cold cost " + case)
        held = case in ("again", "moved", "retired", "changed", "shortagain", "failed",
                        "pi-again", "pi-shrunk", "pi-still")
        expected = dict(pipeline="held" if held else "given")
        if case in ("first", "again", "moved") or case.startswith("pi-"):
            expected["stage"] = "held" if held and case != "moved" else "given"
        if case == "retired":
            expected["stage"] = "retracted"
        omitted = case in ("older", "command", "declined") or case.startswith(("silent", "cost", "task", "cloud"))
        check(row.get("notes") == (None if omitted else expected), "note report " + case)
        print("PASS prompt reuse", case)
    if hub.cases == CLOUD:
        return
    state = root / "state-reuse"
    flight = {row["attempt"]: row for row in map(json.loads, (state / "flight.ndjson").read_text().splitlines())
              if row["kind"] == "runner.turn"}
    length = (state / "fixture-claude-cost-demo.ndjson").stat().st_size
    check(length > 0, "saved receipt")
    for case, size in (("coststart", 0), ("costagain", length)):
        timings = hub.done[case]["timings"]
        check("warm" not in timings and "model_calls" not in timings, "separate timing feature")
        check(flight[case]["warm"] is False, "cold launch fact")
        check(flight[case]["transcript_bytes"] == timings["transcript_bytes"] == size, "size at launch")
        names = ("claude_spawned", "claude_init", "claude_result")
        times = [timings["phases"][key] for key in names]
        check(times == sorted(times) == [flight[case]["phases"][key] for key in names], "Claude lifecycle marks")
        check(times[-1] <= timings["phases"]["model_done"], "Claude finish after result")
    with closing(sqlite3.connect(state / "runner.sqlite")) as db:
        metadata = dict(db.execute("SELECT thread,digest FROM session_repo_rules"))
    check(len(metadata["standing:stored-claude"]) == 64 and metadata["context:stored-pi"] == "1001",
          "stored prompt digest")
    journal = (state / "sessions.ndjson").read_text()
    check(not any(s in journal or s in str(metadata) for s in ("pipeline-data", "repo-rules", "body-")),
          "plaintext in digest store")


def supervised(cases):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.cases = cases
        hub.index, hub.done, hub.end, hub.events = 0, {}, Event(), {}
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()


if __name__ == "__main__":
    rendered(Path(sys.argv[1]).resolve())
    supervised(CASES)
    supervised(CLOUD)
