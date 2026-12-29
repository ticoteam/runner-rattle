"""Recovery of disposable Antigravity conversations under a local UUID."""
from contextlib import closing
from http.server import HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import uuid4

from replay import fake
from threads import Handler, ROOT
from wire import validate_completion, validate_events, validate_start

STEPS = ("logged", "prior", "early404", "continued", "twice", "refused", "cancelled", "quota", "auth", "stepbroken", "link")
CASES = ("missing", "localagain", "move", "again", "strict", "failed", "owed", "late", "network", "race",
         "broken", "strictbroken", "afterbroken", "last", "command", "schedule", "closed", "stream") + STEPS + ("restoredstep",)
REUSE = {"localagain": "missing", "again": "move", "owed": "failed",
         "strictbroken": "broken", "afterbroken": "broken", "last": "broken", "restoredstep": "stepbroken"}
FAKE = r'''
import json, os, sqlite3, sys, time
from contextlib import closing
from pathlib import Path

case = os.environ["TICO_FIXTURE_CASE"]
folder = Path(__file__).parent
def record(label):
    with (folder / case).open("a") as log:
        log.write(label + "\n")

def read(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    record(method)
    return frame

def emit(**frame):
    print(json.dumps(frame), flush=True)

def finish():
    sys.stdin.read()
    sys.exit(0)

record("launch")
emit(id=read("initialize")["id"], result=dict(agentCapabilities=dict(sessionCapabilities=dict(resume={}))))
emit(id=read("authenticate")["id"], result={})
renew = case in ("missing", "move", "failed", "race", "afterbroken", "restoredstep")
remote = "second" if case in ("again", "localagain", "owed", "last") or renew else "first"
if case not in ("missing", "afterbroken", "restoredstep"):
    resume = read("session/resume")
    assert resume["params"]["sessionId"] == ("first" if renew else remote)
    if renew or case in ("strict", "network"):
        reason = "network unavailable" if case == "network" else "Conversation not found"
        emit(id=resume["id"], error=dict(message=reason))
        if case in ("strict", "network"):
            finish()
    else:
        option = dict(id="model", type="select", currentValue="gemini-4-neon", options=[dict(value="gemini-4-neon")])
        emit(id=resume["id"], result=dict(sessionId=remote, configOptions=[option]))
if renew:
    create = read("session/new")
    if case == "race":
        # The child works inside its project. The runner's state directory
        # is relative to the disposable supervisor root.
        home = folder.parent / "state-acp"
        name = (folder / "race-id").read_text()
        target = home / "acp-threads" / (name + ".json")
        target.write_text(json.dumps(dict(conversation_id="winner")))
    emit(id=create["id"], result=dict(sessionId=remote))
request = read("session/prompt")
assert request["params"]["sessionId"] == remote
text = request["params"]["prompt"][0]["text"]
replay = renew or case == "owed"
assert ("latest messages before the current one are replayed here" in text) == replay
assert ("earlier-history" in text) == replay
assert "audience-limited" not in text
assert "body-" + case in text and text.endswith("header-" + case)
record("checked")
if case == "stream":
    def part(key, text):
        emit(method="session/update", params=dict(sessionId=remote, update=dict(
             sessionUpdate="agent_message_chunk", messageId=key, content=dict(type="text", text=text))))
    part("first", "early")
    while not (folder / "observed").exists():
        time.sleep(.02)
    part("first", " late")
    part("next", "new")
    part("next", " message")
    emit(id=request["id"], result=dict(stopReason="end_turn"))
    finish()
if case == "closed":
    print("Error: RESOURCE_EXHAUSTED (code 429): Quota exhausted.", file=sys.stderr)
    stamp = dict(quotaResetDelay="10s", quotaResetTimeStamp="2027-01-01T01:00:00Z", private="fixture-withheld")
    error = dict(code=429, status="RESOURCE_EXHAUSTED", details=[dict(reason="QUOTA_EXHAUSTED", metadata=stamp)])
    print(json.dumps(dict(error=error), indent=2), file=sys.stderr)
    sys.exit(1)
if case in ("command", "schedule"):
    def update(tag, **fields):
        emit(method="session/update", params=dict(sessionId=remote, update=dict(sessionUpdate=tag, **fields)))
    command = case == "command"
    update("tool_call", toolCallId="job", title="run_command" if command else "Run schedule",
           kind="execute" if command else "other", status="in_progress")
    emit(id=request["id"], result=dict(stopReason="end_turn", usage=dict(inputTokens=40, outputTokens=5)))
    update("tool_call_update", toolCallId="job", status="completed")
    update("agent_message_chunk", content=dict(type="text", text="finished " + case))
    update("usage_update")
    finish()
if case in ("logged", "prior", "early404", "continued", "twice", "refused", "cancelled", "quota", "auth", "stepbroken", "link"):
    db = folder.parent / "state-acp" / "fixture-agy-first.db"
    def steps(*rows):
        with closing(sqlite3.connect(db)) as connection, connection:
            db.chmod(0o600)
            connection.execute("CREATE TABLE IF NOT EXISTS steps(idx INTEGER PRIMARY KEY, step_type INTEGER, step_payload BLOB)")
            connection.executemany("INSERT INTO steps(step_type,step_payload) VALUES(?,?)", rows)
    def answer(key, text):
        emit(method="session/update", params=dict(sessionId=remote, update=dict(
             sessionUpdate="agent_message_chunk", messageId=key, content=dict(type="text", text=text))))
    missing = b"Error 404, Message: Requested entity was not found., Status: NOT_FOUND, Details: [fixture-withheld]"
    if case == "logged":
        steps((17, b"Error 503, Message: fixture-withheld, Status: UNAVAILABLE, Details: []"))
    elif case == "early404":
        steps((17, missing))
    elif case == "quota":
        steps((17, b'{"error":{"code":429,"reason":"QUOTA_EXHAUSTED","quotaResetDelay":"5m0s"}}'))
    elif case == "auth":
        steps((17, b"Error 401, Message: fixture-withheld, Status: UNAUTHENTICATED, Details: []"))
    elif case == "stepbroken":
        steps((17, b"Error 400, Message: messages.3.content.0.thinking.signature: Field required, Status: INVALID_ARGUMENT, Details: [fixture-withheld]"))
    elif case == "link":
        alias = db.with_suffix(".backup")
        db.rename(alias)
        db.symlink_to(alias)
    elif case != "prior":
        steps((15, b""), (17, missing))
    if case != "stepbroken":
        answer("start", "first")
    reason = {"cancelled": "cancelled", "auth": "refusal", "stepbroken": "timeout"}.get(case, "end_turn")
    emit(id=request["id"], result=dict(stopReason=reason, usage=dict(inputTokens=100, outputTokens=7)))
    if case in ("continued", "twice", "refused"):
        req = read("session/prompt")
        assert req["params"] == dict(sessionId=remote, prompt=[dict(type="text", text="continue")])
        record("checked")
        if case == "refused":
            emit(id=req["id"], error=dict(message="Antigravity backend unavailable"))
        else:
            answer("end", "second")
            steps((17, missing) if case == "twice" else (15, b""))
            emit(id=req["id"], result=dict(stopReason="end_turn", usage=dict(inputTokens=20, outputTokens=3)))
    finish()
if case == "late":
    emit(id=request["id"], error=dict(message="Session not found"))
    finish()
if case == "broken":
    emit(id=request["id"], error=dict(message="messages.8.content.2.thinking.signature: Field required"))
    finish()
emit(method="session/update", params=dict(sessionId=remote, update=dict(
    sessionUpdate="agent_message_chunk", content=dict(type="text", text="answer"))))
if case == "failed":
    emit(id=request["id"], error=dict(message="synthetic failure"))
elif case != "race":
    emit(id=request["id"], result=dict(stopReason="end_turn"))
finish()
'''


class Hub(Handler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and hub.index == len(hub.done) and hub.index < len(CASES):
            case = CASES[hub.index]
            hub.index += 1
            key = REUSE.get(case, case)
            a = dict(id=case, bot="agent-" + key, config=dict(runtime="antigravity"),
                     fixture_environment=dict(TICO_FIXTURE_CASE=case), run_session=True,
                     lease_seconds=90, after="cursor", conversation=dict(id="room", kind="chat"),
                     history=[dict(id="old", body="earlier-history", from_actor="human:fixture"),
                              dict(id="hidden", body="audience-limited", audience_limited=True),
                              dict(id="cursor", body="cursor")],
                     message=dict(id=case, from_actor="human:fixture", body="body-" + case),
                     run_header="header-" + case)
            if case in ("strict", "strictbroken"):
                a["continue_thread"] = hub.keys[key]
            if case in STEPS:
                a.update(run_failure=True, limit_resets_at=True)
                a["config"].update(synthetic_acp_steps=True, now=1798761600)
            if case == "closed":
                a.update(run_failure=True, limit_resets_at=True)
                a["config"].update(now=1798761600)
            self.reply(dict(attempt=a))
            return
        if op == "events":
            hub.events.append(data)
            if aid == "stream":
                hub.stream.extend(data["events"])
                if any(event["kind"] == "delta" and event["payload"].get("text") == "early"
                       for event in data["events"]):
                    hub.observed.touch()
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
            return
        if op == "heartbeat":
            self.reply(dict(turns_at_once=1))
            return
        if op == "started":
            hub.starts.setdefault(aid, []).append(data)
        if op == "complete":
            if aid == "failed":
                receipt = hub.records / (hub.keys[aid] + ".json")
                hub.partial = json.loads(receipt.read_text())
            if aid in ("broken", "strictbroken"):
                receipt = hub.records / (hub.keys["broken"] + ".json")
                hub.detached.append(json.loads(receipt.read_text()))
            if aid == "stepbroken":
                receipt = hub.records / (hub.keys[aid] + ".json")
                hub.step_detached = json.loads(receipt.read_text())
            hub.done[aid] = data
        self.reply({})
        if len(hub.done) == len(CASES):
            hub.end.set()


def run(root, binary, hub):
    fake = root / "fake"
    fake.mkdir()
    (fake / "antigravity.py").write_text(FAKE)
    hub.stream, hub.observed = [], fake / "observed"
    state = root / "state-acp"
    state.mkdir(mode=0o700)
    hub.records = state / "acp-threads"
    hub.records.mkdir(mode=0o700)
    db_path = state / "runner.sqlite"
    hub.keys = {name: str(uuid4()) for name in CASES if name not in REUSE}
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE sessions(bot TEXT NOT NULL, conversation TEXT NOT NULL, runtime TEXT NOT NULL, "
                   "thread TEXT NOT NULL, PRIMARY KEY(bot,conversation,runtime))")
        for name, local in hub.keys.items():
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", ("agent-" + name, "bot", "antigravity", local))
            if name != "missing":
                receipt = hub.records / (local + ".json")
                receipt.write_text(json.dumps(dict(conversation_id="first")))
                receipt.chmod(0o600)
    (fake / "race-id").write_text(hub.keys["race"])
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="acp", capacity=1,
                  token="synthetic", projects_dir="projects", keep_warm=False)
    (root / "runner.json").write_text(json.dumps(config))
    p = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(40), f"ACP blocked at {hub.index}"
        p.terminate()
        assert p.wait(timeout=10) == 0
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
    for batch in hub.events:
        validate_events(batch)
        assert "fixture-withheld" not in json.dumps(batch)
    with closing(sqlite3.connect(db_path)) as db:
        saved = dict(db.execute("SELECT bot,thread FROM sessions"))
    for case in CASES:
        key = REUSE.get(case, case)
        row = hub.done[case]
        validate_completion(row)
        expected = {"strict": "interrupted", "strictbroken": "interrupted", "broken": "failed",
                    "failed": "failed", "network": "failed",
                    "race": "failed", "late": "failed", "logged": "failed", "early404": "failed",
                    "twice": "failed", "refused": "failed", "cancelled": "interrupted", "quota": "failed",
                    "auth": "failed", "closed": "failed", "stepbroken": "failed"}.get(case, "completed")
        assert row["outcome"] == expected, "ACP outcome " + case
        if case == "strictbroken":
            assert hub.detached == [{"needs_history": True}] * 2
            assert case not in hub.starts and not (fake / case).exists()
            print("PASS ACP", case)
            continue
        calls = (fake / case).read_text().splitlines()
        assert calls.count("launch") == 1, "repeated launch " + case
        expected_calls = int(case not in ("strict", "network"))
        if case in ("continued", "twice", "refused"):
            expected_calls += 1
        if case in ("command", "schedule"):
            assert row["text"] == "finished " + case and (row["tokens_in"], row["tokens_out"]) == (40, 5), case
        if case == "stream":
            chunks = [event["payload"] for event in hub.stream if event["kind"] == "delta"]
            assert hub.observed.is_file() and chunks[0]["text"] == "early"
            assert all(chunk["delta_kind"] == "text" for chunk in chunks)
            assert "".join(chunk["text"] for chunk in chunks) == "early late\n\nnew message"
            assert row["text"] == "new message"
        if case == "closed":
            assert row["failure"]["code"] == "api_error_429" and row["limited"]
            assert row["limit_resets_at"] == "2027-01-01T01:00:00Z" and "fixture-withheld" not in json.dumps(row)
        if case in STEPS:
            both = case in ("continued", "twice")
            assert (row["tokens_in"], row["tokens_out"]) == ((120, 10) if both else (100, 7)), case
            if case == "continued":
                assert row["text"] == "first\n\nsecond"
            if case in ("prior", "link"):
                assert row["text"] == "first"
            if case == "quota":
                assert row["failure"]["code"] == "api_error_429" and row["limited"]
                assert row["limit_resets_at"] == "2027-01-01T00:05:00+00:00"
            if case == "auth":
                assert row["failure"]["code"] == "api_error_401" and not row.get("limited")
            if case == "stepbroken":
                assert hub.step_detached == {"needs_history": True}
                assert "fixture-withheld" not in json.dumps(row)
        assert calls.count("session/prompt") == calls.count("checked") == expected_calls, (
            f"prompt {case}, received {calls.count('session/prompt')}, checked {calls.count('checked')}")
        assert calls.count("session/new") == int(case in ("missing", "move", "failed", "race", "afterbroken", "restoredstep")), "replacement " + case
        start, = hub.starts[case]
        validate_start(start)
        local = saved["agent-" + key]
        assert start["thread_id"] == local and (local != hub.keys[key]) == (key == "missing"), "local ID " + case
        receipt = hub.records / (local + ".json")
        expected_remote = "winner" if key == "race" else "second" if key in ("missing", "move", "failed", "broken", "stepbroken") else "first"
        assert json.loads(receipt.read_text()) == dict(conversation_id=expected_remote), "remote ID " + case
        assert receipt.stat().st_mode & 0o777 == 0o600
        if case in ("move", "missing", "failed"):
            assert row["session"]["why"] == "not_found"
        if case == "failed":
            assert hub.partial == dict(conversation_id="second", needs_history=True)
        if case == "afterbroken":
            assert row["session"]["kind"] == "resumed"
        print("PASS ACP", case)


WAKE = r'''
import json, sys, time
from pathlib import Path

root = Path(__file__).parent
with (root / "processes").open("a") as log:
    print("one", file=log)

def send(**frame):
    print(json.dumps(frame), flush=True)

def read(method):
    req = json.loads(sys.stdin.readline())
    assert req["method"] == method
    return req["id"]

def update(tag, text=""):
    send(method="session/update", params=dict(sessionId="active", update=dict(
        sessionUpdate=tag, content=dict(type="text", text=text))))

for method in ["initialize", "authenticate"]:
    send(id=read(method), result={})
send(id=read("session/new"), result=dict(sessionId="active"))
first = read("session/prompt")
update("agent_message_chunk", "first")
send(id=first, result=dict(stopReason="end_turn"))
while not (root / "allowed").exists():
    time.sleep(.02)
send(id="question", method="session/request_permission", params=dict(
    sessionId="active", toolCall=dict(title="review synthetic-approval"),
    options=[dict(kind="allow_always", optionId="all"), dict(kind="allow_once", optionId="one")]))
update("agent_message_chunk", "late synthetic-approval")
update("usage_update")
answer = json.loads(sys.stdin.readline())
assert answer["id"] == "question"
choice = answer["result"]["outcome"]
if (root / "deny").exists():
    assert choice == dict(outcome="cancelled")
else:
    assert choice == dict(outcome="selected", optionId="one")
    second = read("session/prompt")
    update("agent_message_chunk", "second")
    send(id=second, result=dict(stopReason="end_turn"))
(root / "answered").touch()
sys.stdin.read()
'''


IDENTITY = r'''
import json, sys
from pathlib import Path

root = Path(__file__).parent
log = root / "processes"
with log.open("a") as writer:
    print("one", file=writer)
process = len(log.read_text().splitlines())
turns = {1: ("one", "two"), 2: ("higher",), 3: ("other", "stable")}[process]

def send(**frame):
    print(json.dumps(frame), flush=True)

def read(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    return frame

def answer(req, **result):
    send(id=req["id"], result=result)

answer(read("initialize"), agentCapabilities=dict(sessionCapabilities=dict(resume={})))
answer(read("authenticate"))
session = read("session/new" if process == 1 else "session/resume")
if process > 1:
    assert session["params"]["sessionId"] == "active"
options = [
    dict(type="select", id="model", currentValue="gemini-4-neon",
         options=[dict(value=value) for value in ("gemini-4-neon", "gemini-4-hydrogen")]),
    dict(type="select", id="thinking_level", category="thought_level", currentValue="high",
         options=[dict(value=value) for value in ("medium", "high", "xhigh")])]
answer(session, sessionId="active", configOptions=options)
for index in ([0, 1] if process == 3 else [1]):
    frame = read("session/set_config_option")
    level = "medium" if process == 1 else "xhigh"
    wanted = "gemini-4-hydrogen" if index == 0 else level
    assert frame["params"] == dict(configId=options[index]["id"], sessionId="active", value=wanted)
    options[index]["currentValue"] = wanted
    answer(frame, configOptions=options)
for name in turns:
    frame = read("session/prompt")
    assert name in frame["params"]["prompt"][0]["text"]
    send(method="session/update", params=dict(sessionId="active", update=dict(
        sessionUpdate="agent_message_chunk", content=dict(type="text", text=name))))
    answer(frame, stopReason="end_turn")
sys.stdin.read()
'''


class WakeHub(Handler):
    def do_POST(self):
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        data = json.loads(raw)
        if op == "claim" and hub.woke is None:
            order = ("one", "two", "higher", "other", "stable")
            if hub.count == len(hub.done) and hub.count < len(order):
                name = order[hub.count]
                hub.count += 1
                config = dict(runtime="antigravity",
                              model="gemini-4-hydrogen" if hub.count >= 4 else "gemini-4-neon",
                              reasoning_effort="xhigh" if hub.count >= 3 else "medium")
                self.reply(dict(attempt=dict(id=name, bot="synthetic", prompt=name, thread_id=hub.thread,
                                             config=config, lease_seconds=90)))
            else:
                self.reply({})
            return
        if op == "claim":
            ready = not hub.count or hub.count == 1 and hub.woke and len(hub.posts) == 2
            if ready:
                hub.count += 1
                case = "first" if hub.count == 1 else "second"
                self.reply(dict(attempt=dict(id=case, bot="synthetic", prompt=case, thread_id=hub.thread,
                                             config=dict(runtime="antigravity"), lease_seconds=90)))
                return
        if op == "events":
            hub.events.append(data)
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
            return
        if op == "heartbeat":
            self.reply(dict(turns_at_once=1))
            return
        if op == "complete":
            hub.done[aid] = data
            if aid == "first":
                (hub.folder / "allowed").touch()
        if op == "late-reply":
            hub.posts.append((aid, self.headers.get("Idempotency-Key"), raw))
            if len(hub.posts) == 1:
                self.send_response(503)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.reply(dict(woke=hub.woke))
            return
        self.reply({})


def wake(binary, woke):
    import time
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), WakeHub) as hub:
        root = Path(tmp)
        hub.count, hub.done, hub.posts, hub.events = 0, {}, [], []
        hub.woke, hub.thread = woke, str(uuid4())
        hub.folder = root / "fake"
        hub.folder.mkdir()
        if woke is False:
            (hub.folder / "deny").touch()
        (hub.folder / "antigravity.py").write_text(IDENTITY if woke is None else WAKE)
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="wake", projects_dir="projects",
                   token="synthetic", keep_warm=True, capacity=1, synthetic_afterwatch=True,
                   synthetic_watch_retry_ms=100, synthetic_watch_grants=["synthetic-approval"])
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 18
            expected = 5 if woke is None else 1 + int(woke)
            while len(hub.done) != expected or woke is not None and not (hub.folder / "answered").exists():
                assert proc.poll() is None and time.monotonic() < deadline, (
                    "ACP parked response", woke, hub.count, len(hub.posts), len(hub.done))
                time.sleep(.05)
        finally:
            proc.terminate()
            try:
                assert proc.wait(timeout=10) == 0
            finally:
                hub.shutdown()
        launches = (hub.folder / "processes").read_text().splitlines()
        if woke is None:
            assert len(launches) == 3 and not hub.posts
        else:
            assert launches == ["one"]
            assert len(hub.posts) == 2 and hub.posts[0] == hub.posts[1]
            aid, key, body = hub.posts[0]
            assert aid == "first" and key == "late-reply:first"
            assert json.loads(body) == dict(text="late ••••", asked=["review ••••"])
        for case, data in hub.done.items():
            validate_completion(data)
            assert data["outcome"] == "completed" and data["text"] == case
        for batch in hub.events:
            validate_events(batch)
            assert "synthetic-approval" not in json.dumps(batch)
        print("PASS ACP identity" if woke is None else f"PASS ACP wake {woke}")


BUSY = r'''
import fcntl, json, os, signal, sys, time
from pathlib import Path

root = Path(__file__).parent
first = not (root / "processes").exists()
name = "kept-owner" if first else "next-owner"
with (root / "processes").open("a") as log:
    print(name, file=log)

def send(**frame):
    print(json.dumps(frame), flush=True)

def read(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    return frame

send(id=read("initialize")["id"], result=dict(agentCapabilities=dict(sessionCapabilities=dict(resume={}))))
send(id=read("authenticate")["id"], result={})
session = read("session/new" if first else "session/resume")
if not first:
    assert session["params"]["sessionId"] == "active"
option = dict(id="model", type="select", currentValue="gemini-4-neon", options=[dict(value="gemini-4-neon")])
send(id=session["id"], result=dict(sessionId="active", configOptions=[option]))
req = read("session/prompt")
assert name in req["params"]["prompt"][0]["text"]
send(method="session/update", params=dict(sessionId="active", update=dict(
    sessionUpdate="agent_message_chunk", content=dict(type="text", text=name))))
send(id=req["id"], result=dict(stopReason="end_turn"))
if first:
    while not (root / "allowed").exists():
        time.sleep(.02)
    # Both generated processes must exit to release this descriptor.
    held = (root / "held").open("w")
    fcntl.flock(held, fcntl.LOCK_EX)
    if os.fork() == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while True:
            signal.pause()
    send(method="session/update", params=dict(sessionId="active", update=dict(
        sessionUpdate="tool_call", toolCallId="held", kind="execute", status="in_progress", title="Fixture")))
    if (root / "exit-mode").exists():
        while not (root / "observed").exists():
            time.sleep(.02)
        os._exit(7)
sys.stdin.read()
'''


class BusyHub(Handler):
    def do_POST(self):
        import fcntl
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if op == "heartbeat":
            if "kept_sessions" in data:
                hub.reports.append(data["kept_sessions"])
                if hub.died:
                    (hub.folder / "observed").touch()
                    return self.reply(dict(turns_at_once=1))
                return self.reply(dict(turns_at_once=1, end_kept=["kept-owner"]))
            if hub.reports:
                hub.removed = True
            return self.reply(dict(turns_at_once=1))
        if op == "claim" and hub.count < 2:
            if hub.count:
                if not hub.removed:
                    return self.reply({})
                with (hub.folder / "held").open("r") as held:
                    try:
                        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return self.reply({})
            name = ("kept-owner", "next-owner")[hub.count]
            hub.count += 1
            return self.reply(dict(attempt=dict(id=name, bot="synthetic", thread_id=hub.thread, prompt=name,
                                                run_timings=True, run_timings_turn=True, lease_seconds=90,
                                                config=dict(runtime="antigravity"))))
        if op == "events":
            hub.events.append(data)
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "started":
            hub.starts.append(data)
        if op == "complete":
            hub.done[aid] = data
            if aid == "kept-owner":
                (hub.folder / "allowed").touch()
        self.reply({})


def busy_owner(binary, died):
    import time
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), BusyHub) as hub:
        root = Path(tmp)
        hub.count, hub.done, hub.events, hub.starts = 0, {}, [], []
        hub.removed, hub.reports, hub.thread = False, [], str(uuid4())
        hub.folder = root / "fake"
        hub.folder.mkdir()
        hub.died = died
        if died:
            (hub.folder / "exit-mode").touch()
        (hub.folder / "antigravity.py").write_text(BUSY)
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="kept", projects_dir="projects",
                   token="synthetic", keep_warm=True, capacity=1)
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 25
            while len(hub.done) != 2:
                assert proc.poll() is None and time.monotonic() < deadline, (
                    "ACP retirement", hub.count, len(hub.done), len(hub.reports), hub.removed)
                time.sleep(.05)
        finally:
            proc.terminate()
            try:
                assert proc.wait(timeout=10) == 0
            finally:
                hub.shutdown()
        assert hub.removed and hub.reports == [["kept-owner"]]
        assert (hub.folder / "processes").read_text().splitlines() == ["kept-owner", "next-owner"]
        assert len(hub.starts) == 2
        for body in hub.starts:
            validate_start(body)
        for batch in hub.events:
            validate_events(batch)
        for name, data in hub.done.items():
            validate_completion(data)
            assert data["outcome"] == "completed" and data["text"] == name
            assert data["timings"]["warm"] is False
        print("PASS ACP owner exit removes helper before cold resume" if died else
              "PASS ACP end_kept retires only the busy owner and child before cold resume")


def sign_in(binary):
    """A browser prompt ends Google sign-ins only, and nobody repeats its link."""
    prompt = ("Open the following link to authenticate the ACP server: "
              "https://accounts.sign-in.example/authorize?state=fixture-withheld")
    key = dict(auth_method="gemini-api-key")
    for name, options, method in (
            ("google", {}, "oauth-personal"),
            ("plan", dict(key, synthetic_acp_plan=True), "oauth-personal"),
            ("key", key, "gemini-api-key"),
            ("cloud", dict(auth_method="agent-platform"), "agent-platform"),
            ("exit", key, "gemini-api-key")):
        with fake(binary, "antigravity", **options) as host:
            host.send("turn", prompt="work")
            host.ack("initialize")
            request = host.frames[-1]
            assert request["method"] == "authenticate" and request["params"] == dict(methodId=method), name
            for _ in range(2):
                host.send("in", line=prompt)
            if method == "oauth-personal":
                assert host.frames[-1] == request, "request after refused sign-in " + name
            elif name == "exit":
                host.send("exit", code=1)
            else:
                host.ack("authenticate")
                host.ack("session/new", sessionId="demo")
                host.ack("session/prompt", stopReason="end_turn")
            failures = [e for e in host.events if e["kind"] == "turn_failed"]
            assert "sign-in.example" not in json.dumps(host.events), "sign-in link " + name
            if method == "oauth-personal":
                failure, = failures
                assert failure["code"] == "authentication_failed" and failure["class"] == "permission_error", name
                assert failure["auth_rejected"] and not failure["retryable"] and not failure["limit"], name
                assert "verify_url" not in failure, name
            elif name == "exit":
                failure, = failures
                assert failure["process_exit"] and "auth_rejected" not in failure
            else:
                assert not failures and any(e["kind"] == "turn_completed" for e in host.events), name
        print("PASS ACP sign-in", name)


VERIFY = r'''
import json, os, sqlite3, sys
from contextlib import closing
from pathlib import Path

case = os.environ["TICO_FIXTURE_CASE"]
root = Path(__file__).parent
with (root / "launches").open("a") as log:
    print(case, file=log)

def send(**frame):
    print(json.dumps(frame), flush=True)

def read(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    return frame

for method in ("initialize", "authenticate"):
    frame = read(method)
    if case == "scope" and method == "authenticate":
        assert frame["params"]["methodId"] == "gemini-api-key"
        print("Open the following link to authenticate the ACP server: "
              "https://accounts.sign-in.example/authorize?state=fixture-withheld", flush=True)
    send(id=frame["id"], result={})
send(id=read("session/new")["id"], result=dict(sessionId=case))
req = read("session/prompt")
step = json.loads((root / (case + ".json")).read_text())
db = root.parent / "state-verify" / ("fixture-agy-" + case + ".db")
with closing(sqlite3.connect(db)) as connection, connection:
    db.chmod(0o600)
    connection.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_type INTEGER, step_payload BLOB)")
    connection.execute("INSERT INTO steps(step_type,step_payload) VALUES(17,?)", (step["text"].encode(),))
send(id=req["id"], result=dict(stopReason=step["stop"], usage=dict(inputTokens=9, outputTokens=2)))
sys.stdin.read()
'''

DOMAIN = "sign-in.example"
LINK = "https://accounts.sign-in.example/continue?step=1&proof=" + "synthetic-proof-0123456789" * 3


def refusal(link=LINK, indent=2, **changes):
    detail = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": changes.get("reason", "VALIDATION_REQUIRED"),
              "domain": changes.get("domain", "cloudcode-pa.googleapis.com"),
              "metadata": {} if link is None else dict(validation_url=link)}
    body = dict(error=dict(code=changes.get("code", 403), status="PERMISSION_DENIED",
                           message="fixture-withheld {an unclosed brace", details=[detail]))
    return ("PERMISSION_DENIED (code 403): fixture-withheld\n" + json.dumps(body, indent=indent) +
            "\nfixture-withheld stack")


# step text, stop reason, reserved sign-in domain, link on the event (None without a verification), failure code
REFUSALS = {
    "scope": (refusal(reason="ACCESS_TOKEN_SCOPE_INSUFFICIENT"), "end_turn", DOMAIN, None, None),
    "service": (refusal(domain="other.example"), "end_turn", DOMAIN, None, None),
    "status": (refusal(code=401), "end_turn", DOMAIN, None, None),
    "cut": (refusal()[:120], "end_turn", DOMAIN, None, None),
    "mention": ("fixture-withheld VALIDATION_REQUIRED", "end_turn", DOMAIN, None, None),
    "signedout": ("UNAUTHENTICATED (code 401): fixture-withheld", "end_turn", DOMAIN, None, "api_error_401"),
    "linked": (refusal(), "end_turn", DOMAIN, LINK, "authentication_failed"),
    "refused": (refusal(indent=None), "refusal", DOMAIN, LINK, "authentication_failed"),
    "absent": (refusal(None), "end_turn", DOMAIN, "", "authentication_failed"),
    "lookalike": (refusal("https://accounts.sign-in.example.invalid/verify"), "end_turn", DOMAIN, "",
                  "authentication_failed"),
    "ordinary": (refusal(), "end_turn", None, "", "authentication_failed"),
}


class VerifyHub(Handler):
    def do_POST(self):
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if op == "claim" and hub.count == len(hub.done) and hub.count < len(REFUSALS):
            case = list(REFUSALS)[hub.count]
            hub.count += 1
            config = dict(runtime="antigravity", synthetic_acp_steps=True)
            if case == "scope":
                config.update(auth_method="gemini-api-key", capture_stream="on")
            if REFUSALS[case][2]:
                config["synthetic_verify_host"] = REFUSALS[case][2]
            return self.reply(dict(attempt=dict(id=case, bot=case, prompt=case, thread_id=str(uuid4()),
                                                fixture_environment=dict(TICO_FIXTURE_CASE=case), config=config,
                                                run_failure=True, lease_seconds=90)))
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if op == "events":
            hub.events.setdefault(aid, []).append(data)
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "capture":
            hub.captures.append((aid, data["frames"]))
        if op == "complete":
            hub.done[aid] = data
        self.reply({})
        if len(hub.done) == len(REFUSALS):
            hub.end.set()


def verification(binary):
    """Only the structured account refusal holds a login, with its link in one event field."""
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), VerifyHub) as hub:
        root = Path(tmp)
        hub.count, hub.done, hub.events, hub.end = 0, {}, {}, Event()
        hub.captures = []
        folder = root / "fake"
        folder.mkdir()
        (folder / "antigravity.py").write_text(VERIFY)
        for case, (text, stop, *_) in REFUSALS.items():
            (folder / (case + ".json")).write_text(json.dumps(dict(text=text, stop=stop)))
        (root / "state-verify").mkdir(mode=0o700)
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="verify", projects_dir="projects",
                   token="synthetic", keep_warm=False, capacity=1, synthetic_accounts=True,
                   runtimes=dict(antigravity=dict(installed=True, authenticated="ready")))
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(40), f"ACP verification blocked at {hub.count}"
        finally:
            proc.terminate()
            try:
                assert proc.wait(timeout=10) == 0
            finally:
                hub.shutdown()
        # Every refusal ran once. None was retried or replayed.
        assert (folder / "launches").read_text().splitlines() == list(REFUSALS)
        (captured, trace), = hub.captures
        assert captured == "scope" and "[sign-in prompt omitted]" in trace
        assert "fixture-withheld" not in trace and "sign-in.example" not in trace
        for case, (_, _, _, link, code) in REFUSALS.items():
            row = hub.done[case]
            validate_completion(row)
            assert row["outcome"] == "failed" and not row.get("limited") and "fallback" not in row, case
            assert (row["tokens_in"], row["tokens_out"]) == (9, 2), case
            assert (row.get("failure") or {}).get("code") == code, "failure code " + case
            for batch in hub.events[case]:
                validate_events(batch)
            failure, = [event["payload"] for batch in hub.events[case] for event in batch["events"]
                        if event["kind"] == "error"]
            assert failure.get("verify_url") == link, "verification link " + case
            if link is None:
                assert "auth_rejected" not in row and not failure.get("auth_rejected"), "held login " + case
            else:
                assert row["auth_rejected"] == dict(runtime="antigravity", reason="Account verification required"), case
                assert row["failure"] == dict(kind="permission_error", code=code, retryable=False, capacity=False), case
                assert failure["auth_rejected"] and not failure["limit"], case
            # The link has its own field and appears nowhere else.
            failure.pop("verify_url", None)
            sent = json.dumps([row, hub.events[case]])
            assert "sign-in.example" not in sent and "synthetic-proof" not in sent, "copied link " + case
            assert "fixture-withheld" not in sent, "private step text " + case
            print("PASS ACP verification", case)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Hub) as hub:
        hub.starts, hub.keys, hub.done, hub.events, hub.end, hub.index = {}, {}, {}, [], Event(), 0
        hub.detached = []
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
    for woke in (False, True, None):
        wake(Path(sys.argv[1]).resolve(), woke)
    for died in (False, True):
        busy_owner(Path(sys.argv[1]).resolve(), died)
    sign_in(Path(sys.argv[1]).resolve())
    verification(Path(sys.argv[1]).resolve())
