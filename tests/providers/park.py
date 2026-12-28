"""Observe Codex auto-goals during release, parking and process takeover."""
from http.server import HTTPServer
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from replay import fake, compare
from threads import Handler, ROOT
from wire import validate_completion, validate_start

FAKE = r'''
from pathlib import Path
import json, sys, time

folder = Path(__file__).parent

def emit(**data):
    print(json.dumps(data), flush=True)

def receive(method):
    request = json.loads(sys.stdin.readline())
    assert request["method"] == method
    return request

def wait(name):
    while not (folder / name).exists():
        time.sleep(.01)

def turn(name):
    request = receive("turn/start")
    assert request["params"]["input"][0]["text"] == name
    emit(id=request["id"], result=dict(turn=dict(id=name)))
    emit(method="turn/started", params=dict(threadId="shared", turn=dict(id=name)))
    if name == "first":
        emit(method="thread/goal/updated", params=dict(threadId="shared", goal=dict(status="active")))
    emit(method="turn/completed", params=dict(threadId="shared", turn=dict(id=name, status="completed")))

with (folder / "trace").open("a") as trace:
    print("started", file=trace)
emit(id=receive("initialize")["id"], result={})
receive("initialized")
emit(id=receive("thread/start")["id"], result=dict(thread=dict(id="shared")))
turn("first")
wait("first")
emit(method="turn/started", params=dict(threadId="shared", turn=dict(id="stray")))
pause = receive("thread/goal/set")
assert pause["params"] == dict(threadId="shared", status="paused")
(folder / "paused").touch()
wait("admitted")
emit(id=pause["id"], result=dict(goal=dict(status="paused")))
stop = receive("turn/interrupt")
assert stop["params"] == dict(threadId="shared", turnId="stray")
emit(id=stop["id"], result={})
turn("second")
sys.stdin.read()
'''


def release(binary, case):
    with fake(binary, "codex", keep=True) as host:
        host.send("turn", prompt="demo")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="shared"))
        host.ack("turn/start", turn=dict(id="first"))
        host.incoming(dict(method="turn/started", params=dict(threadId="shared", turn=dict(id="first"))))
        state = "paused" if case == "paused" else "active"
        host.incoming(dict(method="thread/goal/updated", params=dict(threadId="shared", goal=dict(status=state))))
        host.incoming(dict(method="turn/completed", params=dict(threadId="shared", turn=dict(id="first"))))
        update = dict(method="turn/started", params=dict(threadId="shared", turn=dict(id="stray")))
        if case == "before":
            host.incoming(update)
        before = len(host.events)
        host.send("park", elapsed_ms=1000)
        if case != "before":
            host.incoming(update)
        compare(host.incoming(update), [], "duplicate start")
        compare(host.incoming(dict(method="item/agentMessage/delta",
                                   params=dict(threadId="shared", turnId="stray", delta="ignore"))), [], "idle output")
        compare(len(host.events), before, "parked events")
        if case == "paused":
            compare(host.frames[-1]["method"], "turn/start", "already paused")
            return
        query = host.frames[-1]
        compare(query["method"], "thread/goal/set", "pause request")
        compare(query["params"], dict(threadId="shared", status="paused"), "pause thread")
        if case == "timeout":
            compare(host.send("tick", elapsed_ms=5999), [], "early pause timeout")
            host.send("tick", elapsed_ms=6000)
        elif case == "refusal":
            host.incoming(dict(id=query["id"], error=dict(message="fixture")))
        else:
            host.ack("thread/goal/set", goal=dict(status="paused"))
        compare(host.frames[-1]["method"], "turn/interrupt", "stop orphan")
        compare(host.frames[-1]["params"], dict(threadId="shared", turnId="stray"), "stop only orphan")
        compare(host.incoming(dict(id=query["id"], result={})), [], "duplicate pause receipt")
        host.send("turn", prompt="next")
        compare(host.frames[-1]["method"], "turn/start", "take without interrupt acknowledgment")
        compare(len(host.args), 1, "kept process")


def transcript(binary, case):
    with fake(binary, "claude", home="state-sample", session_id="saved", supervised=True,
              synthetic_claude_transcript=True) as host:
        folder = host.folder / "state-sample"
        folder.mkdir(mode=0o700)
        log = folder / "fixture-claude-saved.ndjson"
        stop = "[Request interrupted by user]"
        content = [dict(type="text", text="fixture")]
        if case == "tool":
            content.append(dict(type="tool_use", name="Read", id="call"))
        elif case == "thought":
            content = [dict(type="thinking", thinking="")]
        rows = [dict(type="assistant", uuid="answer", message=dict(content=content))]
        if case == "request":
            rows.append(dict(type="user", uuid="prompt", message=dict(content="fixture")))
        if case in ("refused", "stray"):
            refused = dict(type="tool_result", is_error=True,
                           content="The user doesn't want to proceed with this tool use.")
            rows.append(dict(type="user", uuid="shell", message=dict(content=[refused])))
            if case == "refused":
                stop = "[Request interrupted by user for tool use]"
        if case == "ignored":
            for field in ("isMeta", "isSidechain"):
                rows.append(dict(type="user", uuid="note", message=dict(content="fixture"), **{field: True}))
        if case != "normal":
            rows.append(dict(type="user", uuid="stop", message=dict(content=stop)))
        wire = b"".join((json.dumps(row) + "\n").encode() for row in rows)
        if case == "partial":
            wire += b'{"type":"assistant"'
        if case in ("aligned", "cut"):
            wire = b"earlier\n" + wire + b"x" * ((2 << 20) - len(wire) + int(case == "cut"))
        if case == "invalid":
            wire += b"{broken}\n"
        log.write_bytes(wire)
        log.chmod(0o644 if case == "public" else 0o600)
        if case in ("symlink", "hardlink"):
            alias = folder / "alias"
            log.rename(alias)
            if case == "symlink":
                log.symlink_to(alias)
            else:
                log.hardlink_to(alias)
        host.send("turn", prompt="current")
        args = host.args[0]
        if case in ("answer", "partial", "aligned", "ignored", "refused"):
            compare(args[-4:], ["--resume-session-at", "answer", "--resume", "saved"], "trim trailing stop")
        else:
            assert "--resume-session-at" not in args, case
            compare(args[-2:], ["--resume", "saved"], "retain original session")


def echo(binary, case):
    with fake(binary, "claude", keep=True, session_id="saved") as host:
        host.send("turn", uuid="first", prompt="main")
        host.incoming(dict(type="system", subtype="init", session_id="saved"))
        stub = dict(type="result", subtype="success", num_turns=0, result="")
        if case == "zero-error":
            host.incoming(dict(stub, is_error=True, result="Synthetic request refused"))
            host.send("exit", code=1)
            compare([e["error"] for e in host.events if e["kind"] == "turn_failed"],
                    ["Synthetic request refused"], "zero-turn failure")
            return
        compare(host.incoming(stub), [], "empty prior result")
        host.incoming(dict(type="user", isReplay=True, uuid="first"))
        host.incoming(stub)
        assert any(e["kind"] == "turn_completed" for e in host.events)
        compare(host.send("park"), [], "valid handoff")
        host.events.clear()
        host.send("turn", uuid="second", prompt="next")
        assert host.events[0]["warm"]
        host.send("tick", elapsed_ms=100)
        frame = dict(type="user", isReplay=True, uuid="second", session_id="saved")
        if case == "wrong-init":
            host.incoming(dict(type="system", subtype="init", session_id="other"))
        elif case == "wrong-echo":
            host.incoming(dict(frame, session_id="other"))
        elif case == "mute":
            host.incoming(dict(frame, parent_tool_use_id="agent"))
            host.incoming(dict(frame, uuid="first"))
            host.incoming(dict(type="result", result="stale"))
            compare(host.send("tick", elapsed_ms=120099), [], "early timeout")
            host.send("tick", elapsed_ms=120100)
        else:
            host.incoming(dict(type="system", subtype="init", session_id="saved"))
            host.incoming(dict(type="command_lifecycle"))
            host.incoming(dict(type="system", subtype="status"))
            host.incoming(dict(type="rate_limit_event", rate_limit_info=dict(rateLimitType="five_hour",
                                                                              utilization=.12)))
            assert any(e["kind"] == "rate_limits" for e in host.events)
            if case == "stale":
                host.incoming(dict(type="assistant", message=dict(content=[dict(type="text", text="stale")])))
                host.incoming(dict(type="result", result="stale"))
            elif case == "compaction":
                host.incoming(dict(type="system", subtype="compact_boundary"))
            host.incoming(frame)
            host.incoming(dict(type="result", result="answer"))
            compare([e["text"] for e in host.events if e["kind"] == "message"], ["answer"], "own reply")
            host.send("park")
            compare(host.closed, int(case != "state"), "can park")
            return
        host.incoming(frame)
        host.incoming(dict(type="result", result="stale"))
        assert not any(e["kind"] in ("turn_completed", "message") for e in host.events)
        failure, = [e for e in host.events if e["kind"] == "turn_failed"]
        assert ("did not take the message" if case == "mute" else "another session") in failure["error"]
        compare(host.signals, ["TERM"], "close stale host once")


class ParkHub(Handler):
    def do_POST(self):
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        if action == "claim":
            if hub.count == 2 or (hub.count == 1 and not (hub.folder / "paused").exists()):
                self.reply({})
                return
            case = ("first", "second")[hub.count]
            hub.count += 1
            self.reply(dict(attempt=dict(id=case, bot="fixture", thread_id="shared", lease_seconds=90,
                                         config=dict(runtime="codex"), prompt=case)))
        elif action == "events":
            self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        elif action == "started":
            if aid == "second":
                (hub.folder / "admitted").touch()
            self.reply({})
        elif action == "complete":
            hub.done[aid] = row
            self.reply({})
            (hub.folder / aid).touch()
            if aid == "second":
                hub.end.set()
        elif action == "heartbeat":
            self.reply(dict(turns_at_once=1))
        else:
            self.reply({})


ORDER = ("codex1", "pi1", "pi2", "pi3", "pi4", "pi5", "pi6", "pi7", "pi8", "pi9",
         "claude1", "claude2", "claude3", "claude4", "claude16", "claude17", "claude18",
         "claude19", "claude20", "claude21", "claude22", "claude23", "claude24", "claude25",
         "claude26", "claude27", "claude5", "claude6",
         "claude13", "claude14", "claude15", "claude7", "claude8", "claude9", "claude10",
         "claude11", "claude12", "codex2",
         "codex3", "codex6", "codex7", "codex8", "codex9", "codex4", "codex5")
CHILD = r'''
from pathlib import Path
import json, os, sys

provider = Path(__file__).stem
folder = Path(__file__).parent
thread = provider + "-kept"
revision = "old"

def emit(**fields):
    print(json.dumps(fields), flush=True)

def log(action):
    with (folder / (provider + ".log")).open("a") as file:
        print(action, file=file)

def leave_helper(name):
    import fcntl, signal
    read, write = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(read)
        if name == "claude24" and os.fork() != 0:
            os._exit(0)
        with (folder / (name + ".held")).open("w") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            os.write(write, b"1")
            os.close(write)
            while True:
                signal.pause()
    os.close(write)
    assert os.read(read, 1) == b"1"
    os.close(read)
    if name == "claude24":
        assert os.waitpid(child, 0)[1] == 0

def rpc(method):
    req = json.loads(sys.stdin.readline())
    assert req["method"] == method
    return req

log("launch")
if provider == "pi":
    directory = Path(os.environ["HOME"]) / os.environ["TICO_FIXTURE_PI_DIR"]
    assert directory.stat().st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in directory.iterdir())
    with (folder / "dirs").open("a") as used:
        print(directory.name, file=used)
    config = json.loads((directory / "settings.json").read_text())
    servers = json.loads((directory / "mcp.json").read_text())["mcpServers"]
    assert servers["docs"]["exposure"] == "deferred"
    if sys.argv[sys.argv.index("--provider") + 1] == "tico":
        assert servers["docs"]["url"].endswith("/docs")
        assert config["compaction"]["reserveTokens"] == 250000
        assert not config["retry"]["enabled"]
        models = json.loads((directory / "models.json").read_text())["providers"]["tico"]["models"]
        assert any(m["id"] == "tico-medium-1.1" and m["input"] == ["text", "image"] for m in models)
    else:
        assert servers["docs"]["url"].endswith("/router")
        assert not config and not (directory / "models.json").exists()
if provider == "codex":
    if os.environ.get("TICO_FIXTURE_BROKEN"):
        emit(id=rpc("initialize")["id"], result=dict(userAgent="fixture/0.170.0 (synthetic)"))
        if sys.stdin.readline():
            log("unexpected")
        sys.exit(0)
    emit(id=rpc("initialize")["id"], result=dict(userAgent="fixture/0.171.0 (synthetic)"))
    rpc("initialized")
    setup = json.loads(sys.stdin.readline())
    log(setup["method"])
    options = setup["params"]["config"]
    assert options["features.memories"] is False
    if setup["method"] == "thread/resume":
        assert setup["params"]["threadId"] == thread
    emit(id=setup["id"], result=dict(thread=dict(id=thread)))
for line in sys.stdin:
    req = json.loads(line)
    if provider == "codex":
        assert req["method"] == "turn/start"
        name = req["params"]["input"][0]["text"]
        log(name)
        if name in ("codex7", "codex8", "codex9"):
            assert options["model_verbosity"] == "low"
            level = "medium" if name == "codex7" else "high"
            assert options["model_reasoning_effort"] == req["params"]["effort"] == level
        else:
            assert "model_verbosity" not in options
        if name == "codex5":
            # A retained process accepted a new prompt and crashed before
            # the response arrived. A retry would duplicate that prompt.
            sys.exit(1)
        emit(id=req["id"], result=dict(turn=dict(id=name)))
        emit(method="turn/started", params=dict(threadId=thread, turn=dict(id=name)))
        if name == "codex7":
            content = [dict(type="skill", name="demo", path="/fixture-private/SKILL.md"),
                       dict(type="text", text="$mention"), dict(type="skill", name="../other")]
            for method in ("item/started", "item/completed"):
                emit(method=method, params=dict(threadId=thread, turnId=name,
                     item=dict(type="userMessage", id="um", content=content)))
        emit(method="turn/completed", params=dict(threadId=thread, turn=dict(id=name, status="completed")))
        if name == "codex1":
            sys.exit(0)
    elif provider == "pi":
        if req["type"] == "set_thinking_level":
            log("level " + req["level"])
            continue
        name = req["message"]
        assert sys.argv[sys.argv.index("--session-id") + 1] == thread
        router = name in ("pi4", "pi5", "pi6", "pi7", "pi8", "pi9")
        assert sys.argv[sys.argv.index("--thinking") + 1] == ("low" if router else "high")
        if router:
            assert sys.argv[sys.argv.index("--model") + 1] == "moonshotai/kimi-k3"
        log(name)
        if name == "pi6":
            sys.exit(7)
        emit(type="session", id=thread)
        if name == "pi8":
            emit(type="message_end", message=dict(role="assistant", stopReason="error",
                 errorMessage="synthetic model failure"))
        elif name == "pi3":
            emit(type="message_end", message=dict(role="assistant", content="checking",
                 usage=dict(input=5000, cacheRead=115000, output=2000)))
            emit(type="tool_execution_start", toolName="read")
            emit(type="message_end", message=dict(role="assistant", content=name,
                 usage=dict(input=1000, cacheRead=50000, output=800)))
        else:
            emit(type="message_end", message=dict(role="assistant", content=name, usage=dict(input=348, output=1)))
        emit(type="agent_settled")
    else:
        name = req["message"]["content"][0]["text"]
        if name in ("claude13", "claude14", "claude15"):
            assert revision == ("old" if name == "claude13" else "new")
        if name in ("claude1", "claude2", "claude4", "claude16", "claude17", "claude18"):
            wait = os.environ.get("TICO_FIXTURE_MCP_CONNECTION_NONBLOCKING")
            assert wait == (None if name in ("claude1", "claude2") else "1" if name == "claude17" else "0")
        if name == "claude16":
            assert sys.argv[sys.argv.index("--model") + 1] == "demo-other"
        if name in ("claude26", "claude27"):
            assert os.environ["TICO_FIXTURE_TOOL_FILE"] == "tico-credential-example"
        assert os.environ["TICO_FIXTURE_ENABLE_TOOL_SEARCH"] == ("false" if name == "claude17" else "true")
        if name not in ("claude1", "claude2", "claude5"):
            assert sys.argv[sys.argv.index("--resume") + 1] == thread
        else:
            assert sys.argv[sys.argv.index("--session-id") + 1] == thread
        log(name)
        sid = "standalone" if name == "claude5" else thread
        transcript = folder.parent / "state-park" / ("fixture-claude-" + sid + ".ndjson")
        with transcript.open("a") as stream:
            transcript.chmod(0o600)
            print(json.dumps(req), file=stream)
        emit(type="system", subtype="init", session_id=sid)
        if name == "claude7":
            emit(type="user", isReplay=True, uuid="previous")
            emit(type="result", result="late")
        if name == "claude8":
            emit(type="user", isReplay=True)
        else:
            emit(type="user", isReplay=True, uuid=req["uuid"])
        if name == "claude19":
            sys.exit(1)
        if name in ("claude22", "claude24"):
            leave_helper(name)
        if name == "claude20":
            import fcntl, signal, time
            lease = (folder / "held").open("w")
            fcntl.flock(lease, fcntl.LOCK_EX)
        emit(type="result", result=name)
        if name == "claude20":
            while not (folder / "retire").exists():
                time.sleep(.01)
            (folder / "retiring").touch()
            os.close(1)
            while True:
                signal.pause()
'''


class LifecycleHub(Handler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and hub.count < len(ORDER) and hub.count == len(hub.done):
            case = ORDER[hub.count]
            if case == "claude21" and (hub.folder / "held").is_file():
                # A closed pipe makes the old child unusable before its exit.
                # Wait for that child's lock to drop before claiming the next turn.
                with (hub.folder / "held").open() as lease:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return self.reply({})
            hub.count += 1
            provider = case.rstrip("0123456789")
            config = dict(runtime=provider, rotate_at=1, rotate_after_turns=1)
            if provider == "claude":
                config["synthetic_claude_transcript"] = True
            if case in ("codex4", "codex5"):
                config["model"] = "new-model"
            claim = dict(id=case, bot=provider, lease_seconds=90, prompt=case,
                         thread_id=provider + "-kept", config=config, run_session=True,
                         run_timings=True, run_timings_turn=True)
            if case == "codex6":
                claim["fixture_environment"] = dict(TICO_FIXTURE_BROKEN="yes")
                config["_broken_codex"] = []
            if case in ("codex7", "codex8", "codex9"):
                config.update(verbosity=" LOW ", reasoning_effort="medium" if case == "codex7" else "high")
            if provider == "pi":
                config.update(synthetic_pi_agent=True, model="tico-medium-1.1", compact_at=750000,
                              synthetic_gateway_url=f"http://127.0.0.1:{hub.server_port}/v1/gateway",
                              gateway_inputs={"tico-medium-1.1": ["text", "image", "pdf"]},
                              gateway_limits={"tico-medium-1.1": dict(contextWindow=1000000, maxTokens=128000)},
                              synthetic_repository_mcp=dict(docs=dict(type="http",
                                  url=f"http://127.0.0.1:{hub.server_port}/docs")))
                if case in ("pi1", "pi2"):
                    config["reasoning_effort"] = "HIGH" if case == "pi1" else "xhigh"
                if case in ("pi4", "pi5", "pi6", "pi7", "pi8", "pi9"):
                    config["model"] = "kimi-k3"
                    config["synthetic_repository_mcp"]["docs"]["url"] = f"http://127.0.0.1:{hub.server_port}/router"
                if case == "pi3":
                    claim["usage_requests"] = True
                if case in ("pi5", "pi6", "pi7", "pi8", "pi9"):
                    claim["fixture_environment"] = dict(TICO_FIXTURE_FRESH="fixture")
            if provider == "claude" and case != "claude5":
                claim.update(synthetic_subscription=dict(synthetic=True, kind="claude_token",
                             runtime="claude", revision=1, id="plan-b" if case == "claude3" else "plan-a"))
            if case == "claude16":
                config["model"] = "demo-other"
            if case == "claude17":
                claim["fixture_environment"] = dict(TICO_FIXTURE_MCP_CONNECTION_NONBLOCKING="1",
                                                    TICO_FIXTURE_ENABLE_TOOL_SEARCH="false")
            if case in ("claude26", "claude27"):
                claim["fixture_environment"] = dict(TICO_FIXTURE_TOOL_FILE="tico-credential-example")
            self.reply(dict(attempt=claim))
            return
        if op == "events":
            hub.events.setdefault(aid, []).extend(data["events"])
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
            return
        if op == "heartbeat":
            self.reply(dict(turns_at_once=1))
            return
        transcript = hub.folder.parent / "state-park" / "fixture-claude-claude-kept.ndjson"
        if (op, aid) in (("complete", "claude9"), ("started", "claude12")):
            with transcript.open("a") as stream:
                print(json.dumps(dict(type="user", uuid="other", message=dict(content="outside"))), file=stream)
        if (op, aid) == ("complete", "claude10"):
            transcript.unlink()
        if (op, aid) == ("complete", "claude20"):
            (hub.folder / "retire").touch()
        if (op, aid) == ("complete", "claude13"):
            script = hub.folder / "claude.py"
            stamp = script.stat()
            replacement = hub.folder / "updated.py"
            replacement.write_text(CHILD.replace('revision = "old"', 'revision = "new"'))
            os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            replacement.replace(script)
        if op == "started":
            hub.starts.append((aid, data))
        if op == "complete":
            hub.done[aid] = data
        self.reply({})
        if len(hub.done) == len(ORDER):
            hub.end.set()


def run(root, binary, hub):
    hub.folder = root / "fake"
    hub.folder.mkdir()
    cycles = hub.RequestHandlerClass is LifecycleHub
    if cycles:
        for provider in ("codex", "pi", "claude"):
            (hub.folder / (provider + ".py")).write_text(CHILD)
    else:
        (hub.folder / "codex.py").write_text(FAKE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="park", projects_dir="projects",
               token="synthetic", keep_warm=True, capacity=1)
    if cycles:
        cfg["harness_versions"] = dict(codex=dict(broken=["0.170.0"]))
        hub.events = {}
    (root / "runner.json").write_text(json.dumps(cfg))
    p = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(25), f"parked handoff stopped at {hub.count}"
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
    if cycles:
        assert [key for key, _ in hub.starts] == [case for case in ORDER if case != "codex6"]
        validate_completion(hub.done["codex6"])
        assert hub.done["codex6"]["outcome"] == "failed"
        assert any("known-broken release" in e["payload"].get("error", "") for e in hub.events["codex6"])
        calls = [e["payload"] for e in hub.events["codex7"] if e["kind"] == "tool"]
        assert [row["status"] for row in calls] == ["started", "completed"]
        assert calls[0]["skill"] == "demo" and "fixture-private" not in json.dumps(hub.events)
        for case, body in hub.starts:
            validate_start(body)
            assert body["thread_id"] == case.rstrip("0123456789") + "-kept"
            row = hub.done[case]
            validate_completion(row)
            if case == "claude12":
                assert row["outcome"] == "interrupted" and not row.get("text")
                continue
            failed = case in ("codex5", "pi6", "pi8", "claude19")
            assert row["outcome"] == ("failed" if failed else "completed"), "outcome " + case
            fresh = case in ("codex1", "claude1", "claude5", "pi1")
            assert row["session"]["kind"] == ("new" if fresh else "resumed"), "session " + case
            warm = case in ("codex3", "codex5", "codex9", "pi2", "pi3", "pi6", "pi8",
                            "claude2", "claude7", "claude13", "claude15", "claude19", "claude22", "claude24")
            assert row["timings"]["warm"] == warm, "warm " + case
            if case.startswith("claude"):
                active = [e["payload"] for e in hub.events[case]
                          if e["kind"] == "status" and e["payload"].get("state") == "active" and "warm" in e["payload"]]
                assert len(active) == 1 and active[0]["warm"] == warm, "active " + case
                if warm:
                    assert "warm_miss" not in active[0], case
                elif case in ("claude26", "claude27"):
                    assert active[0]["warm_miss"] == "credential_file", case
                else:
                    assert active[0]["warm_miss"] == ("new_session" if fresh else "none_kept"), case
            if case == "claude2":
                phases = row["timings"]["phases"]
                assert "claude_spawned" not in phases and phases["claude_init"] <= phases["claude_result"]
                assert row["timings"]["transcript_bytes"] > 0
            if case == "pi3":
                usage = row["usage"]
                assert (usage["input_tokens"], usage["cached_tokens"], usage["output_tokens"]) == (6000, 165000, 2800)
                assert usage["segments"][0]["requests"] == [[5000, 115000, 2000], [1000, 50000, 800]]
            assert "rotated" not in row and "fallback" not in row
            if not case.startswith("codex") and not failed:
                assert row["text"] == case
        assert (hub.folder / "pi.log").read_text().splitlines() == [
            "launch", "pi1", "level max", "pi2", "level low", "pi3", "launch", "pi4",
            "launch", "pi5", "pi6", "launch", "pi7", "pi8", "launch", "pi9"]
        assert len(set((hub.folder / "dirs").read_text().splitlines())) == 5
        assert not list((root / "state-park").glob("pi-agent-*"))
        assert (hub.folder / "retiring").exists(), "parked child did not reach output close"
        for name in ("claude22", "claude24"):
            with (hub.folder / (name + ".held")).open() as lease:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert (hub.folder / "claude.log").read_text().splitlines() == [
            "launch", "claude1", "claude2", "launch", "claude3", "launch", "claude4",
            "launch", "claude16", "launch", "claude17", "launch", "claude18",
            "claude19", "launch", "claude20", "launch", "claude21",
            "claude22", "launch", "claude23", "claude24", "launch", "claude25",
            "launch", "claude26", "launch", "claude27",
            "launch", "claude5", "launch", "claude6", "claude13", "launch", "claude14", "claude15",
            "claude7", "launch", "claude8", "launch", "claude9", "launch", "claude10", "launch", "claude11"]
        assert (hub.folder / "codex.log").read_text().splitlines() == [
            "launch", "thread/start", "codex1", "launch", "thread/resume", "codex2", "codex3",
            "launch", "launch", "thread/resume", "codex7", "launch", "thread/resume", "codex8", "codex9",
            "launch", "thread/resume", "codex4", "codex5"]
        print("PASS warm Pi and Claude, cold Codex resume, completed exit and unreplayed crash")
        return
    assert (hub.folder / "trace").read_text().splitlines() == ["started"]
    for name in ("first", "second"):
        validate_completion(hub.done[name])
        assert hub.done[name]["outcome"] == "completed"
    print("PASS parked Codex pause before second prompt")


PROBE = r'''
from pathlib import Path
import json, sys
assert sys.argv[1:] == ["probe", "claude", "sample"]
version = Path("fake/claude.py").read_text().splitlines()[0].removeprefix("# ")
with Path("queries").open("a") as log:
    print(version, file=log)
print(json.dumps(dict(synthetic=True, installed=True, authenticated="ready", version=version)))
'''

PROGRAM = r'''
from pathlib import Path
import json, sys
request = json.loads(sys.stdin.readline())
name = request["message"]["content"][0]["text"]
options = ["--name", "--thinking-display", "--effort"]
with (Path(__file__).parent / "options").open("a") as log:
    print(json.dumps([name, *[flag in sys.argv for flag in options]]), file=log)
thread = sys.argv[sys.argv.index("--session-id") + 1]
print(json.dumps(dict(type="system", subtype="init", session_id=thread)), flush=True)
print(json.dumps(dict(type="result", result="done")), flush=True)
sys.stdin.read()
'''


class ReprobeHub(Handler):
    def do_GET(self):
        self.reply([])

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and hub.index == len(hub.done) and hub.index < len(hub.order):
            case = hub.order[hub.index]
            hub.index += 1
            return self.reply(dict(attempt=dict(id=case, bot=case, lease_seconds=90, prompt=case,
                config=dict(runtime="claude", reasoning_effort="high", synthetic_claude_version="2.1.999 (Claude Code)"))))
        if op == "events":
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if op == "started":
            validate_start(data)
        if op == "complete":
            if aid == "again":
                install_fixture(hub.folder, "2.1.75 (Claude Code)")
            if aid == "older":
                install_fixture(hub.folder, "unrecognized")
            hub.done[aid] = data
        self.reply({})
        if len(hub.done) == len(hub.order):
            hub.end.set()


def install_fixture(folder, version):
    staged = folder / "next.py"
    staged.write_text("# " + version + "\n" + PROGRAM)
    staged.replace(folder / "claude.py")


def reprobe(root, binary, hub):
    hub.folder = root / "fake"
    hub.folder.mkdir()
    (hub.folder / "tool.py").write_text(PROBE)
    install_fixture(hub.folder, "2.1.332 (Claude Code)")
    hub.order = ("modern", "again", "older", "unknown")
    hub.index, hub.done, hub.end = 0, {}, Event()
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="probe", capacity=1,
                  runtimes=dict(claude=dict(probe="sample", managed_settings=True)))
    (root / "runner.json").write_text(json.dumps(config))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(35), f"reprobe blocked at case {hub.index}"
        for name in hub.order:
            validate_completion(hub.done[name])
            assert hub.done[name]["outcome"] == "completed", "probe launch " + name
        observations = [json.loads(line) for line in (hub.folder / "options").read_text().splitlines()]
        assert observations == [["modern", True, True, True], ["again", True, True, True],
                                ["older", False, False, True], ["unknown", False, False, False]], "version flags"
        assert (root / "queries").read_text().splitlines() == [
            "2.1.332 (Claude Code)", "2.1.75 (Claude Code)", "unrecognized"], "version cache"
    finally:
        child.terminate()
        assert child.wait(timeout=10) == 0
    print("PASS Claude release reprobe, reuse, rollback and unknown flag handling")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), ReprobeHub) as hub:
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            reprobe(Path(tmp), binary, hub)
        finally:
            hub.shutdown()
    for case in ("before", "after", "timeout", "refusal", "paused"):
        release(binary, case)
        print("PASS parked Codex", case)
    for case in ("zero-error", "mute", "wrong-init", "wrong-echo", "stale", "compaction", "state"):
        echo(binary, case)
        print("PASS parked Claude", case)
    for case in ("answer", "partial", "aligned", "cut", "ignored", "normal", "refused", "stray", "request",
                 "tool", "thought", "invalid", "public", "symlink", "hardlink"):
        transcript(binary, case)
        print("PASS synthetic Claude transcript", case)
    for handler in (ParkHub, LifecycleHub):
        with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), handler) as hub:
            hub.done, hub.count, hub.end, hub.starts = {}, 0, Event(), []
            Thread(target=hub.serve_forever, daemon=True).start()
            try:
                run(Path(tmp), binary, hub)
            finally:
                hub.shutdown()
