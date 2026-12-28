"""Supervised synthetic provider startup, controls, continuity and usage."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import UUID
from wire import validate_completion, validate_events, validate_start

PROVIDERS = ("codex", "claude", "antigravity", "pi")
TURNS = [(p, n) for p in PROVIDERS for n in ("first", "second")]
TURNS += [(p, "steer") for p in PROVIDERS]
TURNS += [("codex", case) for case in ("drop", "refused", "carry")]
TURNS += [("codex", "goal"), ("codex", "stale-goal")]
TURNS += [("codex", "imported"), ("codex", "fenced"), ("codex", "after-drop"),
          ("codex", "goal-repeat"), ("codex", "cursor")]
TURNS += [("pi", "late-read"), ("pi", "late-return")]
GOAL = dict(id="sample-goal", status="active", updated_at="r1", objective="sample objective")
SUPERVISOR = Path(__file__).resolve().parents[2] / "supervisor.py"

# The child asserts all setup frames before producing a reply. A missing
# resume flag or an unexpected request therefore fails its synthetic turn.
CHILD = r'''
import json, os, sys
from pathlib import Path
provider = Path(__file__).stem
session = "session-" + provider
args = sys.argv[1:]

def emit(**fields):
    print(json.dumps(fields), flush=True)

def receive(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method and frame["jsonrpc"] == "2.0"
    return frame

def rpc(method, **fields):
    request = receive(method)
    emit(id=request["id"], result=fields)
    return request["params"]

def checked(prompt, resumed):
    if prompt.endswith("after-drop"):
        assert resumed and "previous turn in this session was interrupted" in prompt
        return "after-drop"
    if prompt in ("imported", "fenced", "cursor", "goal-repeat"):
        assert resumed == (prompt in ("imported", "goal-repeat"))
    elif prompt in ("first", "second"):
        assert prompt == ("second" if resumed else "first")
    else:
        assert prompt in ("steer", "drop", "refused", "carry", "goal", "late-read", "late-return") and not resumed
    return prompt

if provider == "pi":
    assert args[:2] == ["--mode", "rpc"]
    resumed = args[args.index("--session-id") + 1] == session
    request = json.loads(sys.stdin.readline())
    assert request["type"] == "prompt"
    prompt = checked(request["message"], resumed)
    emit(type="session", id=session)
    if prompt in ("steer", "late-read", "late-return"):
        steer = json.loads(sys.stdin.readline())
        assert steer["type"] == "steer" and "fixture update" in steer["message"]
        if prompt == "steer":
            emit(type="response", command="steer", id=steer["id"], success=True)
        if prompt == "late-return":
            emit(type="agent_settled")
            emit(type="response", command="steer", id=steer["id"], success=True)
            clear = json.loads(sys.stdin.readline())
            assert clear["type"] == "clear_queue"
            emit(type="response", command="clear_queue", id=clear["id"], success=True,
                 data=dict(steering=[steer["message"]]))
            follow = json.loads(sys.stdin.readline())
            assert follow["type"] == "prompt" and follow["message"].count("fixture update") == 1
    emit(type="message_update", assistantMessageEvent=dict(type="text_delta", delta=prompt))
    emit(type="message_end", message=dict(role="assistant", content=prompt, usage=dict(input=5, output=1)))
    emit(type="agent_end")
    emit(type="agent_settled")
    if prompt == "late-read":
        emit(type="response", command="steer", id=steer["id"], success=True)
        clear = json.loads(sys.stdin.readline())
        assert clear["type"] == "clear_queue"
        emit(type="response", command="clear_queue", id=clear["id"], success=True, data=dict(steering=[]))
elif provider == "claude":
    assert args[args.index("--input-format") + 1] == "stream-json"
    resumed = "--resume" in args
    if resumed:
        assert args[args.index("--resume") + 1] == session
    request = json.loads(sys.stdin.readline())
    assert request["type"] == "user" and request["uuid"]
    prompt = checked(request["message"]["content"][0]["text"], resumed)
    if prompt in ("first", "second"):
        assert args.count("--settings") == 1
        settings = json.loads(args[args.index("--settings") + 1])
        assert settings == dict(showThinkingSummaries=True, outputStyle="Concise", autoMemoryDirectory="memory/claude")
        assert ("--name" in args) == (prompt == "first")
        if prompt == "first":
            assert args[args.index("--name") + 1] == "Tico fixture-claude"
        assert args[args.index("--effort") + 1] == "xhigh"
        assert args[args.index("--thinking-display") + 1] == "summarized"
        assert os.environ["TICO_FIXTURE_CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "120000"
        assert os.environ["TICO_FIXTURE_ENABLE_TOOL_SEARCH"] == "true"
    emit(type="system", subtype="init", session_id=session)
    if prompt == "steer":
        steer = json.loads(sys.stdin.readline())
        assert steer["type"] == "user" and steer["priority"] == "next"
        assert "fixture update" in steer["message"]["content"][0]["text"]
        emit(type="result", result="not-yet")
        emit(type="user", isReplay=True, uuid=steer["uuid"])
    usage = dict(input_tokens=5, output_tokens=1)
    if prompt in ("first", "second"):
        usage.update(input_tokens=2, cache_read_input_tokens=2, cache_creation_input_tokens=1,
                     cache_creation=dict(ephemeral_1h_input_tokens=1))
        emit(type="stream_event", event=dict(type="message_start", message=dict(id="sample", usage=usage)))
    emit(type="stream_event", event=dict(type="content_block_delta", delta=dict(type="text_delta", text=prompt)))
    emit(type="result", result=prompt, usage=usage)
elif provider == "codex":
    assert "app-server" in args
    rpc("initialize", userAgent="fixture")
    receive("initialized")
    request = json.loads(sys.stdin.readline())
    assert request["method"] in ("thread/start", "thread/resume")
    resumed = request["method"] == "thread/resume"
    if request["params"].get("model") == "fixture-goal":
        session = "session-goal"
    if resumed:
        if request["params"]["threadId"] == "session-imported":
            session = "session-imported"
        assert request["params"]["threadId"] == session
    emit(id=request["id"], result=dict(thread=dict(id=session)))
    first = json.loads(sys.stdin.readline())
    set_goal = first["method"] == "thread/goal/set"
    if set_goal:
        assert first["params"]["objective"].startswith("sample objective ")
        assert first["params"]["status"] == "active"
        emit(id=first["id"], result=dict(goal=dict(status="active")))
        first = receive("turn/start")
    assert first["method"] == "turn/start"
    emit(id=first["id"], result=dict(turn=dict(id="sample-turn")))
    params = first["params"]
    assert params["threadId"] == session and params["summary"] == "auto"
    prompt = checked(params["input"][0]["text"], resumed)
    assert set_goal == (prompt == "goal")
    common = dict(threadId=session, turnId="sample-turn")
    emit(method="turn/started", params=dict(threadId=session, turn=dict(id="sample-turn")))
    if prompt == "first":
        emit(id="r1", method="item/permissions/requestApproval", params=common)
        refusal = json.loads(sys.stdin.readline())
        assert refusal["id"] == "r1" and refusal["result"] == dict(permissions={}, scope="turn")
        emit(id="r2", method="fixture/unsupported", params=common)
        unknown = json.loads(sys.stdin.readline())
        assert unknown["id"] == "r2" and unknown["error"]["code"] == -32601
        emit(id="r3", method="mcpServer/elicitation/request",
             params=dict(common, serverName="fixture_demo", mode="form", requestedSchema=dict(properties={})))
        answer = json.loads(sys.stdin.readline())
        assert answer["id"] == "r3" and answer["result"] == dict(action="accept", content={})
    if prompt == "goal":
        emit(method="turn/completed", params=dict(threadId=session, turn=dict(id="sample-turn", status="completed")))
        common["turnId"] = "continued"
        emit(method="turn/started", params=dict(threadId=session, turn=dict(id="continued")))
        emit(method="thread/goal/updated", params=dict(threadId=session, goal=dict(
            status="complete", note="done", objective="sample objective")))
    elif prompt == "goal-repeat":
        emit(method="thread/goal/updated", params=dict(threadId=session, goal=dict(
            status="complete", note="already set", objective="sample objective")))
    elif prompt in ("steer", "drop", "carry", "refused"):
        steer = receive("turn/steer")
        assert steer["params"]["clientUserMessageId"] == "m1"
        assert steer["params"]["expectedTurnId"] == "sample-turn"
        assert "fixture update" in steer["params"]["input"][0]["text"]
        if prompt == "refused":
            emit(id=steer["id"], error=dict(message="no active turn to steer"))
        else:
            emit(id=steer["id"], result={})
        record = dict(type="userMessage", clientId="m1")
        emit(method="thread/started", params=dict(thread=dict(id="child", parentThreadId=session)))
        emit(method="item/started", params=dict(threadId="child", turnId="nested", item=record))
        if prompt == "drop":
            emit(method="turn/completed", params=dict(threadId=session,
                 turn=dict(id="sample-turn", status="interrupted")))
            sys.stdin.read()
            sys.exit(0)
        elif prompt in ("refused", "carry"):
            emit(method="turn/completed", params=dict(threadId=session,
                 turn=dict(id="sample-turn", status="completed")))
            more = rpc("turn/start", turn=dict(id="continued"))
            text = more["input"][0]["text"]
            assert text.count("fixture update") == 1 and text.index("fixture update") < text.index("second update")
            assert "just as your previous reply finished" in text
            common["turnId"] = "continued"
            emit(method="turn/started", params=dict(threadId=session, turn=dict(id="continued")))
        else:
            emit(method="item/completed", params=dict(common, item=record))
    emit(method="item/agentMessage/delta", params=dict(common, delta=prompt))
    emit(method="item/completed", params=dict(common, item=dict(
         id="sample-item", type="agentMessage", text=prompt, phase="final_answer")))
    usage = dict(inputTokens=5, outputTokens=1, totalTokens=6)
    emit(method="thread/tokenUsage/updated", params=dict(common, tokenUsage=dict(last=usage, total=usage)))
    emit(method="turn/completed", params=dict(threadId=session, turn=dict(id=common["turnId"], status="completed")))
else:
    assert provider == "antigravity" and "acp" in args
    rpc("initialize", agentCapabilities=dict(sessionCapabilities=dict(resume={})), agentInfo=dict(version="1.5.0"))
    rpc("authenticate")
    request = json.loads(sys.stdin.readline())
    assert request["method"] in ("session/new", "session/resume")
    resumed = request["method"] == "session/resume"
    if resumed:
        assert request["params"]["sessionId"] == session
    emit(id=request["id"], result=dict(sessionId=session))
    if resumed:
        setup = receive("session/set_config_option")
        assert setup["params"] == dict(sessionId=session, configId="model", value="gemini-4-neon")
        emit(id=setup["id"], result=dict(configOptions=[
            dict(type="select", id="model", currentValue="gemini-4-neon", options=[dict(value="gemini-4-neon")]),
            dict(type="select", id="thinking_level", category="thought_level", currentValue="high",
                 options=[dict(value="high")])]))
    req = receive("session/prompt")
    prompt = checked(req["params"]["prompt"][0]["text"], resumed)
    assert req["params"]["sessionId"] == session
    if prompt == "first":
        options = [dict(kind="allow_always", optionId="always"), dict(kind="allow_once", optionId="once")]
        for current in ("other", session):
            emit(id="question", method="session/request_permission",
                 params=dict(sessionId=current, options=options, toolCall=dict(toolCallId="synthetic")))
            answer = json.loads(sys.stdin.readline())
            expected = dict(outcome="selected", optionId="once") if current == session else dict(outcome="cancelled")
            assert answer["id"] == "question" and answer["result"]["outcome"] == expected
    if prompt == "steer":
        steer = receive("session/prompt")
        assert steer["params"]["sessionId"] == session
        assert "fixture update" in steer["params"]["prompt"][0]["text"]
        emit(id=steer["id"], result=dict(stopReason="end_turn", usage=dict(inputTokens=3, outputTokens=1)))
    emit(method="session/update", params=dict(sessionId=session, update=dict(
        sessionUpdate="agent_message_chunk", messageId="m", content=dict(type="text", text=prompt))))
    usage = dict(inputTokens=2, outputTokens=0) if prompt == "steer" else dict(inputTokens=5, outputTokens=1)
    emit(id=req["id"], result=dict(stopReason="end_turn", usage=usage))

sys.stdin.read()
'''


class FakeHub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, value, status=200):
        wire = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)

    def do_GET(self):
        if self.path.endswith("/goal"):
            self.server.goals.add(self.path.split("/")[-2])
            self.answer(dict(goal=GOAL))
            return
        self.answer([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path == "/api/v2/jobs/claim":
            i = hub.started
            if i >= len(TURNS) or i != len(hub.done):
                self.answer({})
                return
            provider, prompt = TURNS[i]
            hub.started += 1
            suffix = "" if prompt in ("first", "second") else "-" + prompt
            if prompt == "after-drop":
                suffix = "-drop"
            if prompt == "goal-repeat":
                suffix = "-goal"
            attempt = dict(id=f"p{i}", bot="fixture-" + provider + suffix,
                prompt=prompt, config=dict(runtime=provider), lease_seconds=90, run_session=True)
            if provider == "codex" and prompt == "first":
                attempt["config"]["fixture_elicitation"] = True
            if provider == "claude" and prompt in ("first", "second"):
                attempt["config"].update(synthetic_claude_version="2.1.354 (Claude Code)", compact_at=120000,
                    output_style="Concise", synthetic_auto_memory=True, reasoning_effort="XHIGH")
                attempt.update(usage_requests=True, usage_request_main=prompt == "first",
                               usage_cache_writes=prompt == "first", usage_cache_write_1h=True)
            if prompt in ("goal", "goal-repeat"):
                attempt.update(chat_goal=GOAL, task=dict(goal=dict(goal_id=GOAL["id"])))
                attempt["config"]["model"] = "fixture-goal"
            if prompt == "cursor":
                attempt.update(message=dict(id="message-cursor", body=prompt, refs=dict(command="fixture")))
            if prompt == "stale-goal":
                attempt.update(message=dict(refs=dict(goal_action="clear",
                               goal_id=GOAL["id"], goal_revision="r0")))
            if prompt == "fenced":
                attempt["session_fence"] = 4
            self.answer(dict(attempt=attempt))
        elif self.path.endswith("/started"):
            hub.starts.append(data)
            hub.thread_ids[self.path.split("/")[-2]] = data["thread_id"]
            hub.begun.add(self.path.split("/")[-2])
            self.answer({})
        elif self.path.endswith("/inputs"):
            aid = self.path.split("/")[-2]
            _, case = TURNS[int(aid[1:])]
            messages = []
            if case in ("steer", "drop", "refused", "carry", "late-read", "late-return"):
                m1 = dict(id="m1", body="fixture update", from_actor="human:sample")
                messages = [m1, m1]
                if case in ("carry", "refused"):
                    messages.append(dict(id="m2", body="second update", from_actor="human:sample"))
            self.answer(dict(messages=messages))
        elif self.path.endswith("/ack"):
            aid, _, mid, _ = self.path.split("/")[-4:]
            provider, _ = TURNS[int(aid[1:])]
            if self.headers.get("Idempotency-Key") != f"input-ack:{aid}:{mid}":
                hub.inconsistent = True
            acks = hub.acks.setdefault(aid, [])
            acks.append(mid)
            status = 404 if provider == "pi" else 503 if provider == "claude" and len(acks) == 1 else 200
            self.answer({}, status)
        elif self.path.endswith("/events"):
            aid = self.path.split("/")[-2]
            hub.batches.append(data)
            if aid in hub.done:
                hub.inconsistent = True
            for row in data["events"]:
                prior = hub.events.setdefault(aid, {}).setdefault(row["seq"], row)
                if prior != row:
                    hub.inconsistent = True
            self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/complete"):
            aid = self.path.split("/")[-2]
            if aid in hub.done or data["last_seq"] != len(hub.events.get(aid, {})):
                hub.inconsistent = True
            hub.done[aid] = data
            self.answer({})
            if len(hub.done) == len(TURNS):
                hub.end.set()
        elif self.path.endswith("/heartbeat"):
            self.answer(dict(turns_at_once=1))
        else:
            self.answer({})


def check(value, label):
    if not value:
        raise AssertionError(label)


def sequence(provider, prompt):
    # The adapter sees turn_completed. The hub receives a separate completion
    # after the ordinary events and a diagnostic for an acknowledged stop.
    if provider == "codex":
        if prompt == "drop":
            return ["status", "diagnostic"]
        active = ["status"] * (2 if prompt in ("refused", "carry", "goal") else 1)
        goals = ["goal"] if prompt in ("goal", "goal-repeat") else []
        return active + goals + ["delta", "message", "tokens"]
    answers = ["message"] * (2 if provider == "pi" else 1)
    extra = ["status", "status"] if prompt == "late-return" else []
    return extra + ["status", "delta", "tokens"] + answers + ["status"]


def run(root, binary, hub):
    state = root / "state-fixture"
    state.mkdir(mode=0o700)
    database = state / "runner.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE sessions(bot TEXT NOT NULL, conversation TEXT NOT NULL, runtime TEXT NOT NULL, "
                   "thread TEXT NOT NULL, PRIMARY KEY(bot,conversation,runtime))")
        db.executemany("INSERT INTO sessions VALUES(?,?,?,?)", [
            ("fixture-codex-imported", "bot", "codex", "session-imported"),
            ("fixture-codex-fenced", "bot", "codex", "session-moved")])
    (root / "fake").mkdir()
    for provider in PROVIDERS:
        (root / "fake" / (provider + ".py")).write_text(CHILD)
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="fixture", capacity=1,
                  projects_dir="projects", token="synthetic", keep_warm=False)
    (root / "runner.json").write_text(json.dumps(config))
    runner = subprocess.Popen([sys.executable, SUPERVISOR, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        check(hub.end.wait(timeout=45), f"timed out with {len(hub.done)} completions")
        runner.terminate()
        output = runner.communicate(timeout=10)[0]
        check(runner.returncode == 0 and json.loads(output)["finished"] == len(TURNS), "supervisor stop")
    finally:
        if runner.poll() is None:
            runner.terminate()
            try:
                runner.wait(timeout=5)
            except subprocess.TimeoutExpired:
                runner.kill()
                runner.wait()
    check(not hub.inconsistent, "non-idempotent event")
    for request in hub.starts:
        validate_start(request)
    for batch in hub.batches:
        validate_events(batch)
    acp_thread = None
    for i, (provider, prompt) in enumerate(TURNS):
        aid = f"p{i}"
        completion = hub.done[aid]
        validate_completion(completion)
        if prompt == "stale-goal":
            check(aid in hub.goals and aid not in hub.begun, "stale controller launched")
            check(completion["outcome"] == "completed", "stale control unsettled")
            print("PASS supervisor revision gate")
            continue
        events = hub.events[aid]
        label = f"{provider} {prompt}"
        check(list(events) == list(range(1, completion["last_seq"] + 1)), label + " event order")
        kinds = [row["kind"] for row in events.values()]
        check(kinds == sequence(provider, prompt), label + " stream " + ",".join(kinds))
        resumed = prompt in ("second", "imported", "after-drop", "goal-repeat")
        check(completion["session"]["kind"] == ("resumed" if resumed else "new"), label + " report")
        if prompt == "goal":
            statuses = [e for e in events.values() if e["kind"] == "goal"]
            check(len(statuses) == 1 and statuses[0]["payload"]["status"] == "met", "native goal")
        expected = []
        if prompt in ("steer", "late-read", "late-return"):
            expected = ["m1", "m1"] if provider == "claude" else ["m1"]
        if prompt in ("carry", "refused"):
            expected = ["m1", "m2"]
        check(hub.acks.get(aid, []) == expected, label + " acknowledgements")
        if prompt == "drop":
            check(events[2]["payload"] == dict(interruption_complete=True), "stop confirmation")
            check(completion.get("outcome") == "interrupted" and completion.get("undelivered") == ["m1"],
                  "unread input delivered on stop")
            print("PASS supervisor", label)
            continue
        check(completion.get("outcome") == "completed", label + " outcome")
        check(completion.get("text") == prompt, label + " text")
        expected_thread = "session-imported" if prompt == "imported" else "session-" + provider
        if prompt in ("goal", "goal-repeat"):
            expected_thread = "session-goal"
        local, = [row["data"] for row in map(json.loads, (state / (aid + ".outbox")).read_text().splitlines())
                  if row["op"] == "completion"]
        if provider == "antigravity":
            expected_thread = hub.thread_ids[aid]
            check(str(UUID(expected_thread)) == expected_thread, "local ACP identifier")
            if prompt == "first":
                acp_thread = expected_thread
            else:
                check((expected_thread == acp_thread) == resumed, "local ACP resumption")
            folder = state / "acp-threads"
            receipt = folder / (expected_thread + ".json")
            check(folder.stat().st_mode & 0o777 == 0o700, "private ACP directory")
            check(receipt.stat().st_mode & 0o777 == 0o600, "private ACP receipt")
            check(json.loads(receipt.read_text()) == dict(conversation_id="session-antigravity"),
                  "remote ACP conversation")
        check(local.get("thread_id") == expected_thread, label + " session")
        check(completion.get("tokens_in") == 5 and completion.get("tokens_out") == 1, label + " usage")
        usage = completion["usage"]
        if provider == "claude" and prompt in ("first", "second"):
            check(usage["input_tokens"] == (2 if prompt == "first" else 3) and usage["cached_tokens"] == 2
                  and usage["output_tokens"] == 1, "uncached input")
            check(usage["segments"][0]["requests"] == ([[3, 2, 1, 1]] if prompt == "first" else [[3, 2, 1]]),
                  "negotiated request tuple")
            for field in ("cache_write_tokens", "cache_write_1h_tokens"):
                check(usage.get(field) == (1 if prompt == "first" else None), "cache write negotiation")
        else:
            check(usage["input_tokens"] == 5 and usage["output_tokens"] == 1 and usage["cached_tokens"] == 0,
                  label + " completion meter")
        print("PASS supervisor", label)
    with closing(sqlite3.connect(database)) as db:
        phases = {(a, m): p for a, m, p in db.execute("SELECT attempt_id,message_id,phase FROM inputs")}
        for i, (_, case) in enumerate(TURNS):
            if case in ("steer", "drop", "refused", "carry", "late-read", "late-return"):
                phase = "carried" if case == "drop" else "acked"
                check(phases.get((f"p{i}", "m1")) == phase, case + " input mirror")
            if case in ("refused", "carry"):
                check(phases.get((f"p{i}", "m2")) == "acked", case + " second input")
        row = db.execute("SELECT epoch FROM session_epochs WHERE bot=? AND conversation_id=?",
                         ("fixture-codex-fenced", "\0computer")).fetchone()
        check(row == (4,), "computer fence mirror")
        row = db.execute("SELECT thread FROM sessions WHERE bot=?", ("fixture-codex-imported",)).fetchone()
        check(row == ("session-imported",), "imported thread")
        row = db.execute("SELECT digest FROM session_repo_rules WHERE thread=?", ("goal:session-goal",)).fetchone()
        check(row == ("sample-goal@r1",), "goal mirror")
        row = db.execute("SELECT message FROM session_cursors WHERE thread=?", ("session-codex",)).fetchone()
        check(row == ("message-cursor",), "cursor mirror")
        check((state / "sessions.ndjson").stat().st_mode & 0o077 == 0, "session journal permissions")
        print("PASS SQLite session and input mirrors")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), FakeHub) as hub:
        hub.done, hub.events, hub.end, hub.acks = {}, {}, Event(), {}
        hub.starts, hub.batches, hub.thread_ids = [], [], {}
        hub.goals, hub.begun = set(), set()
        hub.started, hub.inconsistent = 0, False
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
