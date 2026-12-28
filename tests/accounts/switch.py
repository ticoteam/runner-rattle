"""Compare managed and operator thread IDs over fresh supervised processes."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        hub = self.server
        if self.path.endswith("/runners/assignments"):
            return self.reply([])
        if self.path.endswith("/credential-runtime"):
            hub.reads += 1
            rows = [dict(row, kind=row["runtime"] + "_login", revision=1)
                    for row in hub.job.get("subscriptions", [])]
            for row in rows:
                if row["runtime"] == "antigravity":
                    row["encoding"] = "legacy" if row["id"] == "alpha" else "unified"
                    if hub.job["id"] == "invalid":
                        row["encoding"] = "unknown"
            return self.reply(dict(subscriptions=rows))
        self.reply({})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            hub.beats.append(body["capabilities"])
        elif self.path.endswith("/jobs/claim") and not hub.sent:
            hub.sent = True
            return self.reply(dict(attempt=hub.job))
        elif self.path.endswith("/events"):
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        elif self.path.endswith("/complete"):
            hub.completion = body
            self.reply({})
            hub.done.set()
            return
        self.reply({})


child = """
import json, sys
from pathlib import Path

def emit(**data):
    print(json.dumps(data), flush=True)

def recv():
    return json.loads(sys.stdin.readline())

root = Path(__file__).resolve().parents[1]
if Path(__file__).stem == "claude":
    request = recv()
    flag = "--resume" if "--resume" in sys.argv else "--session-id"
    mode = "resumed" if flag == "--resume" else "new"
    session = sys.argv[sys.argv.index(flag) + 1]
    (root / "trace").write_text(json.dumps([mode, session]))
    emit(type="system", subtype="init", session_id=session)
    emit(type="user", isReplay=True, uuid=request["uuid"])
    emit(type="result", result="ok")
else:
    emit(id=recv()["id"], result={})
    assert recv()["method"] == "initialized"
    thread = recv()
    assert thread["method"] in ("thread/start", "thread/resume")
    if thread["method"] == "thread/resume":
        mode, session = "resumed", thread["params"]["threadId"]
    else:
        mode, session = "new", (root / "current").read_text()
    (root / "trace").write_text(json.dumps([mode, session]))
    emit(id=thread["id"], result=dict(thread=dict(id=session)))
    turn = recv()
    assert turn["method"] == "turn/start"
    emit(id=turn["id"], result=dict(turn=dict(id="turn")))
    emit(method="turn/started", params=dict(threadId=session, turn=dict(id="turn")))
    emit(method="turn/completed", params=dict(threadId=session, turn=dict(id="turn", status="completed")))
"""


acp = r"""
import json, sys
from pathlib import Path

def recv(method):
    msg = json.loads(sys.stdin.readline())
    assert msg["method"] == method
    return msg["id"]

def emit(**data):
    print(json.dumps(data), flush=True)

root = Path(__file__).resolve().parents[1]
aid = (root / "current").read_text()
path = Path(sys.argv[sys.argv.index("--gemini-dir") + 1])
if aid in ("local", "again"):
    assert path == Path("state-switch")
else:
    assert path.parent == Path("state-switch") and path.name.startswith("acp-plan-")
    assert not any(label in str(path) for label in ("alpha", "beta"))
    folder = root / path
    marker = folder / "fixture-format"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert list(folder.iterdir()) == [marker]
    assert marker.stat().st_mode & 0o777 == 0o600
    assert marker.read_text() == ("legacy" if aid in ("first", "return") else "unified")
    with (root / "homes").open("a") as seen:
        print(path.name, file=seen)
emit(id=recv("initialize"), result=dict(agentCapabilities=dict(sessionCapabilities=dict(resume={}))))
auth = recv("authenticate")
if aid == "refused":
    (root / "trace").write_text(json.dumps(["refused", ""]))
    emit(id=auth, error=dict(message="synthetic refusal"))
    assert not sys.stdin.read()
else:
    emit(id=auth, result={})
    request = json.loads(sys.stdin.readline())
    assert request["method"] in ("session/new", "session/resume")
    fresh = request["method"] == "session/new"
    session = aid if fresh else request["params"]["sessionId"]
    option = dict(id="model", type="select", currentValue="gemini-4-neon",
                  options=[dict(value="gemini-4-neon")])
    emit(id=request["id"], result=dict(sessionId=session, configOptions=[option]))
    prompt = recv("session/prompt")
    (root / "trace").write_text(json.dumps(["new" if fresh else "resumed", session]))
    if aid == "replace":
        marker.unlink()
        marker.write_text("replacement")
    emit(id=prompt, result=dict(stopReason="end_turn"))
    sys.stdin.read()
"""


def step(root, hub, runtime, aid, plan, session, injected=None, fence=None):
    hub.sent, hub.reads, hub.beats = False, 0, []
    hub.done = threading.Event()
    hub.job = dict(id=aid, bot="sample", thread_id=aid, lease_seconds=60, prompt=aid,
                   config=dict(runtime=runtime), run_session=True)
    if injected:
        hub.job["_profile_binding"] = injected
    if fence is not None:
        hub.job["session_fence"] = fence
    if plan:
        hub.job["subscriptions"] = [dict(synthetic=True, runtime=runtime, id=plan)]
    if runtime == "antigravity":
        hub.job.pop("thread_id")
        cfg = json.loads((root / "runner.json").read_text())
        cfg["synthetic_acp_plans"] = aid != "disabled"
        (root / "runner.json").write_text(json.dumps(cfg))
    (root / "current").write_text(aid)
    trace = root / "trace"
    trace.unlink(missing_ok=True)
    p = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                         stdout=subprocess.DEVNULL)
    try:
        assert hub.done.wait(12), aid
    finally:
        p.terminate()
        assert p.wait(timeout=10) == 0
    assert hub.reads == int(bool(plan) and aid != "disabled") and hub.beats, aid
    assert {"model_subscriptions_v1", "plan_switch_resume_v1"} <= set(hub.beats[0]), aid
    assert ("antigravity_plan_v1" in hub.beats[0]) == (runtime == "antigravity" and aid != "disabled"), aid
    if runtime == "antigravity":
        homes = list((root / "state-switch").glob("acp-plan-*"))
        if aid == "replace":
            assert len(homes) == 1 and (homes[0] / "fixture-format").read_text() == "replacement"
        else:
            assert not homes, aid
        if aid in ("disabled", "invalid", "refused"):
            assert hub.completion["outcome"] == "failed", aid
            if aid == "refused":
                assert json.loads(trace.read_text()) == ["refused", ""]
            else:
                assert not trace.exists()
            return
    assert hub.completion["outcome"] == "completed", aid
    mode = "new" if session == aid else "resumed"
    assert hub.completion["session"]["kind"] == mode, aid
    assert json.loads(trace.read_text()) == [mode, session], aid


def profiles(root, hub):
    # A hub-provided binding cannot redirect the local lookup. Changing a
    # registration to share the operator leaves the isolated session alone.
    config = root / "runner.json"
    spec = json.loads(config.read_text())
    directory = "profiles/work"
    spec["default_profile"] = "work"
    signatures = {shared: hashlib.sha256(json.dumps([directory, shared]).encode()).hexdigest()
                  for shared in (True, False)}
    for shared, aid, expected, fence in [
        (False, "own", "own", 0),
        (True, "shared", "shared", 0),
        (False, "own-again", "own", 0),
        (True, "shared-again", "shared", 0),
        (False, "cleared", "cleared", 1),
        (True, "survived", "shared", 0),
    ]:
        spec["profiles"] = dict(work=dict(dir=directory, share_operator=shared))
        config.write_text(json.dumps(spec))
        step(root, hub, "codex", aid, "", expected, signatures[not shared], fence)
    db = sqlite3.connect(f"file:{root / 'state-switch/runner.sqlite'}?mode=ro", uri=True)
    try:
        entries = db.execute("SELECT conversation,thread FROM sessions WHERE bot=? AND runtime=?",
                             ("sample", "codex")).fetchall()
    finally:
        db.close()
    keys = {thread: json.loads(name.removeprefix("scoped:"))[2] for name, thread in entries
            if thread in ("cleared", "shared")}
    assert keys == {"cleared": ["work", signatures[False]], "shared": ["work", signatures[True]]}
    print("Managed profile bindings matched Python digests and isolated sharing and fences", flush=True)


with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for runtime in ("claude", "codex", "antigravity"):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-switch-", dir="/tmp") as tmp:
                directory = Path(tmp)
                (directory / "fake").mkdir()
                (directory / "fake" / (runtime + ".py")).write_text(acp if runtime == "antigravity" else child)
                config = dict(url=f"http://127.0.0.1:{server.server_port}", runner_id="switch",
                              synthetic_accounts=True, synthetic_plans=True, capacity=1)
                (directory / "runner.json").write_text(json.dumps(config))
                step(directory, server, runtime, "first", "alpha", "first")
                step(directory, server, runtime, "local", "", "local")
                step(directory, server, runtime, "second", "beta", "second" if runtime == "codex" else "first")
                step(directory, server, runtime, "again", "", "local")
                step(directory, server, runtime, "return", "alpha", "first")
                if runtime == "codex":
                    profiles(directory, server)
                if runtime == "antigravity":
                    for failure in ("disabled", "invalid", "refused"):
                        step(directory, server, runtime, failure, "beta", "")
                    step(directory, server, runtime, "replace", "beta", "first")
                    homes = (directory / "homes").read_text().splitlines()
                    assert len(homes) == len(set(homes)) == 5
            print("Managed plan switch, local separation and restart passed for", runtime, flush=True)
    finally:
        server.shutdown()
        thread.join(timeout=5)
