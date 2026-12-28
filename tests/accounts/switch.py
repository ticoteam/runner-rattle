"""Compare managed and operator thread IDs over fresh supervised processes."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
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
            return self.reply(dict(subscriptions=[dict(row, kind=row["runtime"] + "_login", revision=1)
                                                  for row in hub.job.get("subscriptions", [])]))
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


def step(root, hub, runtime, aid, plan, session):
    hub.sent, hub.reads, hub.beats = False, 0, []
    hub.done = threading.Event()
    hub.job = dict(id=aid, bot="sample", thread_id=aid, lease_seconds=60, prompt=aid,
                   config=dict(runtime=runtime), run_session=True)
    if plan:
        hub.job["subscriptions"] = [dict(synthetic=True, runtime=runtime, id=plan)]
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
    assert hub.reads == int(bool(plan)) and hub.beats, aid
    assert "model_subscriptions_v1" in hub.beats[0], aid
    assert hub.completion["outcome"] == "completed", aid
    mode = "new" if session == aid else "resumed"
    assert hub.completion["session"]["kind"] == mode, aid
    assert json.loads(trace.read_text()) == [mode, session], aid


with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for runtime in ("claude", "codex"):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-switch-", dir="/tmp") as tmp:
                directory = Path(tmp)
                (directory / "fake").mkdir()
                (directory / "fake" / (runtime + ".py")).write_text(child)
                config = dict(url=f"http://127.0.0.1:{server.server_port}", runner_id="switch",
                              synthetic_accounts=True, synthetic_plans=True, capacity=1)
                (directory / "runner.json").write_text(json.dumps(config))
                step(directory, server, runtime, "first", "alpha", "first")
                step(directory, server, runtime, "local", "", "local")
                step(directory, server, runtime, "second", "beta", "first" if runtime == "claude" else "second")
                step(directory, server, runtime, "again", "", "local")
                step(directory, server, runtime, "return", "alpha", "first")
            print("Managed plan switch, local separation and restart passed for", runtime, flush=True)
    finally:
        server.shutdown()
        thread.join(timeout=5)
