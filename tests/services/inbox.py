"""Managed synthetic rewrite scripts for each eligible offer family."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
one, two = "inbox_rewrites_v1", "inbox_rewrites_v2"
claude = ["claude-secretless", "claude-login"]
codex = ["codex-answer", "codex-early", "codex-blocked", "codex-network", "codex-request",
         "codex-tool", "codex-wrong", "codex-large", "codex-mismatch"]
acp = ["acp-legacy", "acp-unified", "acp-blocked", "acp-permission", "acp-tool", "acp-quota",
       "acp-drift", "acp-invalid", "acp-stop"]
accepted = set(claude + codex[:2] + acp[:2])


def job(case):
    rt = case.split("-")[0]
    model = dict(claude="claude-sonnet-5-6", codex="gpt-demo", acp="gemini-demo")[rt]
    if rt == "acp":
        rt = "antigravity"
    sub = dict(id="synthetic", synthetic=True, runtime=rt, kind=rt + "_login")
    if case == "claude-secretless":
        sub["kind"] = "claude_token"
    if rt == "antigravity":
        sub["encoding"] = "legacy" if case == "acp-legacy" else "unified"
    return dict(id=case, subscription=sub, model=model, source='{"example":1}', system="Summarize")


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, code=200):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
            self.wfile.flush()
            if self.server.request.wait(8):
                self.wfile.write(b'id: 2\nevent: runner\ndata: {"kind":"restart"}\n\n')
                self.wfile.flush()
                self.server.finished.wait(10)
            return
        self.reply([] if self.path.endswith("/assignments") else {})

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            caps = data["capabilities"]
            hub.beats.append(caps)
            if hub.legacy and two in caps:
                detail = "body.capabilities.%d: unknown" % caps.index(two)
                return self.reply(dict(error=dict(detail=detail)), 422)
            hub.ready.set()
            if hub.drain:
                if data.get("restart", {}).get("since"):
                    hub.acknowledged.set()
                return self.reply(dict(runner_drain=True, restart=hub.request.is_set()))
        if self.path.endswith("/runner-claude-logins"):
            hub.polls.append(data)
            return self.reply(dict(inbox_rewrites=True))
        if self.path.endswith("/runner-inbox-rewrites/claim"):
            hub.claims += 1
            assert hub.ready.wait(5)
            assert data == {} and not hub.active
            assert not hub.folder.exists() or not any(hub.folder.iterdir())
            if hub.queue:
                hub.active = hub.queue.pop(0)
                assert (hub.active in claude or two in hub.beats[-1]) and one in hub.beats[-1]
                return self.reply(dict(job=job(hub.active)))
            hub.idle.set()
        if self.path.endswith("/runner-inbox-rewrites/complete"):
            assert hub.active and not any(hub.folder.iterdir())
            assert set(data) == {"id", "result"} and data["id"] == hub.active
            hub.done[hub.active] = data["result"]
            hub.active = ""
        self.reply({})


child = r'''
from pathlib import Path
import json, os, sys
idx = int(Path.cwd().parent.name.split("-")[-1]) - 1
case = cases[idx]
assert not sys.argv[1:] and not list(Path.cwd().iterdir())
assert Path.home() == Path.cwd().parent / "home" and not list(Path.home().iterdir())
assert not any(key in os.environ for key in ("HUB_API_URL", "HUB_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"))
def get():
    return json.loads(sys.stdin.readline())
def read(method):
    msg = get()
    assert msg["method"] == method and msg["jsonrpc"] == "2.0"
    return msg
def send(**data):
    print(json.dumps(data), flush=True)
def ack(msg, **fields):
    send(id=msg["id"], result=fields)
def done():
    assert not sys.stdin.read()
    with (Path(__file__).parent / "done").open("a") as f:
        print(case, file=f)
    sys.exit()
if case.startswith("claude-"):
    row = get()
    assert row == dict(runtime="claude", system="Summarize", source='{"example":1}', tools=[],
                       effort="low", model="claude-sonnet-5-6")
    if draining:
        import time
        here = Path(__file__).parent
        (here / "entered").touch(exist_ok=False)
        while not (here / "release").exists():
            time.sleep(.02)
    send(type="result", subtype="success", result="answer")
    done()
init = read("initialize")
version = "1.2.3" if case.endswith("-blocked") else "1.2.4"
if case.startswith("codex-"):
    assert init["params"]["capabilities"]["experimentalApi"]
    ack(init, userAgent="codex-cli/" + version)
    if case == "codex-blocked":
        done()
    read("initialized")
    login = read("account/login/start")
    assert login["params"] == dict(type="fixture", synthetic=True)
    ack(login, type="fixture")
    thread = read("thread/start")
    p = thread["params"]
    assert p["developerInstructions"] == "Summarize" and p["ephemeral"] and p["model"] == "gpt-demo"
    assert p["sandbox"] == "read-only" and p["approvalPolicy"] == "untrusted" and p["approvalsReviewer"] == "user"
    assert p["config"]["mcp_servers"] == {} and p["config"]["web_search"] == "disabled"
    assert not any(v for k, v in p["config"].items() if k.startswith("features."))
    ack(thread, model=p["model"], modelProvider="openai", sandbox=dict(type="readOnly", networkAccess=case=="codex-network"),
        thread={"id":"thread"}, approvalPolicy="untrusted", approvalsReviewer="user")
    if case == "codex-network":
        done()
    turn = read("turn/start")
    p = turn["params"]
    assert p["threadId"] == "thread" and p["sandboxPolicy"] == dict(type="readOnly", networkAccess=False)
    assert p["effort"] == "low" and p["input"] == [dict(type="text", text='{"example":1}')]
    if case == "codex-request":
        send(id=100, method="item/commandExecution/requestApproval", params={})
        assert get()["result"] == {"decision":"decline"}
        done()
    if case == "codex-tool":
        send(method="item/started", params=dict(item=dict(type="commandExecution")))
        done()
    if case == "codex-wrong":
        send(id=99, result={})
        done()
    early = case in ("codex-early", "codex-mismatch")
    if not early:
        ack(turn, turn=dict(id="t"))
    send(method="item/agentMessage/delta", params={"delta":"answer" if early else "ignored"})
    if not early:
        item = dict(type="agentMessage", text="x" * 4097 if case == "codex-large" else "answer")
        send(method="item/completed", params=dict(item=item))
        send(method="item/completed", params=dict(item=dict(item, phase="commentary", text="ignored")))
    send(method="turn/completed", params=dict(threadId="thread", turn=dict(status="completed", id="t")))
    if early:
        ack(turn, turn=dict(id="different" if case=="codex-mismatch" else "t"))
    done()
assert init["params"]["clientCapabilities"] == {}
print("fixture startup")
ack(init, agentInfo=dict(version="agy_acp_server_" + version))
if case == "acp-blocked":
    done()
login = read("authenticate")
assert login["params"] == dict(methodId="fixture")
ack(login)
session = read("session/new")
assert session["params"]["mcpServers"] == []
model = "gemini-demo-low" if case == "acp-legacy" else "gemini-demo"
def options(current, level):
    return [dict(type="select", id="model", currentValue=current, options=[dict(options=[dict(value=model)])]),
            dict(type="select", id="effort", category="thought_level", currentValue=level, options=[dict(value="low")])]
ack(session, sessionId="../invalid" if case=="acp-invalid" else "local", configOptions=options("other","high"))
if case == "acp-invalid":
    done()
setting = read("session/set_config_option")
assert setting["params"] == dict(sessionId="local", configId="model", value=model)
ack(setting, configOptions=options(model, "high"))
effort = read("session/set_config_option")
assert effort["params"] == dict(sessionId="local", configId="effort", value="low")
ack(effort, configOptions=options("other" if case=="acp-drift" else model, "low"))
if case == "acp-drift":
    done()
prompt = read("session/prompt")
text = prompt["params"]["prompt"][0]["text"]
assert text.startswith("Summarize") and text.endswith('{"example":1}')
if case in ("acp-permission", "acp-tool"):
    if case == "acp-permission":
        send(id=55, method="session/request_permission", params={})
        assert get()["result"]["outcome"]["outcome"] == "cancelled"
    else:
        send(method="session/update", params=dict(sessionId="local", update={"sessionUpdate":"tool_call"}))
    assert read("session/cancel")["params"] == {"sessionId":"local"}
    done()
def emit(message, text, session="local"):
    update = dict(sessionUpdate="agent_message_chunk", messageId=message, content=dict(type="text", text=text))
    send(method="session/update", params=dict(sessionId=session, update=update))
emit("first", "skipped")
emit("second", "ans")
emit("second", "ignored", "other")
emit("second", "wer")
if case == "acp-quota":
    emit("second", "⚠ Quota limit reached")
ack(prompt, stopReason="cancelled" if case=="acp-stop" else "end_turn")
done()
'''


def exercise(root, hub, legacy, drain=""):
    hub.drain, hub.claims = drain, 0
    hub.request, hub.acknowledged, hub.finished = threading.Event(), threading.Event(), threading.Event()
    cases = claude if legacy else claude + codex + acp
    hub.legacy, hub.folder, hub.queue = legacy, root / ".rattle-rewrites", cases.copy()
    hub.ready, hub.idle = threading.Event(), threading.Event()
    hub.done, hub.beats, hub.polls, hub.active = {}, [], [], ""
    cfg = dict(runner_id="inbox", url=f"http://127.0.0.1:{hub.server_port}", capacity=1,
               synthetic_accounts=True, synthetic_plans=True, synthetic_acp_plans=True,
               synthetic_attempt_plans=True, synthetic_inbox=True,
               harness_versions={k: dict(broken=["1.2.3"]) for k in ("codex", "antigravity")})
    if drain:
        cfg.update(stop_drain=drain == "stop", synthetic_idle_exit_secs=1,
                   synthetic_restart=True, synthetic_events=drain == "restart")
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    (root / "fake/rewrite.py").write_text(f"cases = {cases!r}\ndraining = {bool(drain)!r}\n" + child)
    proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)
    try:
        if drain:
            deadline = time.monotonic() + 8
            while not (root / "fake/entered").exists():
                assert proc.poll() is None and time.monotonic() < deadline, (drain, hub.active, hub.done)
                time.sleep(.02)
            time.sleep(1.3)
            assert proc.poll() is None and hub.claims == 1 and not hub.done
            if drain == "restart":
                hub.request.set()
                assert hub.acknowledged.wait(6), (hub.beats, proc.poll())
            else:
                proc.terminate()
            time.sleep(.4)
            assert proc.poll() is None and hub.claims == 1 and not hub.done
            folder, = hub.folder.iterdir()
            assert all((folder / name).is_dir() for name in ("home", "config", "work"))
            (root / "fake/release").touch()
            assert proc.wait(timeout=8) == 0
            assert hub.claims == 1 and hub.done == {claude[0]: "answer"} and hub.queue == claude[1:]
            assert not any(hub.folder.iterdir())
            assert (root / "fake/done").read_text().splitlines() == claude[:1]
            print("PASS busy inbox blocks idle and", drain, "until one result, no second claim")
            return
        end = time.monotonic() + 40
        while not hub.idle.wait(.05):
            assert proc.poll() is None and time.monotonic() < end, ("rewrite incomplete", hub.active, len(hub.done))
    finally:
        hub.finished.set()
        if proc.poll() is None:
            proc.terminate()
        assert proc.wait(timeout=10) == 0
    assert one in hub.beats[0] and two in hub.beats[0] and (two not in hub.beats[-1]) == legacy
    assert "model_subscriptions_v1" in hub.beats[-1] and hub.polls[0]["live"] == []
    assert all("attempt_credentials_v1" in caps for caps in hub.beats)
    assert list(hub.done) == cases and not any(hub.folder.iterdir())
    for case in cases:
        assert hub.done[case] == ("answer" if case in accepted else None), case
    assert (root / "fake/done").read_text().splitlines() == cases


with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        for legacy in (True, False):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-inbox-", dir="/tmp") as tmp:
                exercise(Path(tmp), server, legacy)
        for mode in ("stop", "restart"):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-inbox-", dir="/tmp") as tmp:
                exercise(Path(tmp), server, True, mode)
    finally:
        server.shutdown()
        t.join(timeout=5)
print("Managed inbox v1 Claude and v2 Codex and ACP handshakes, outcomes and refusals passed")
