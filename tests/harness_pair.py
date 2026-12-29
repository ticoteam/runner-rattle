"""Managed harness compatibility, automatic fallback and observed side effects."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading

from restart import Endpoint

CASES = ("legacy", "crossed", "clean", "tool")
CHILD = r"""
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
provider = pathlib.Path(__file__).stem
with (root / "children").open("a") as out:
    print(provider, file=out)

def emit(**row):
    print(json.dumps(row), flush=True)

for line in sys.stdin:
    req = json.loads(line)
    if provider == "pi":
        assert req["type"] == "prompt"
        if req["message"] == "tool":
            emit(type="tool_execution_start", toolName="test", toolCallId="one")
        emit(type="message_end", message=dict(role="assistant", stopReason="error", errorMessage="usage limit"))
        emit(type="agent_settled")
        sys.stdin.read()
        break
    assert provider == "codex"
    method = req["method"]
    if method == "initialize":
        emit(id=req["id"], result={})
    if method == "thread/start":
        emit(id=req["id"], result=dict(thread=dict(id="fresh")))
    if method == "turn/start":
        emit(id=req["id"], result=dict(turn=dict(id="turn")))
        emit(method="turn/started", params=dict(threadId="fresh", turn=dict(id="turn")))
        emit(method="item/completed", params=dict(threadId="fresh", turnId="turn",
             item=dict(type="agentMessage", phase="final_answer", id="one", text="fallback reply")))
        emit(method="turn/completed", params=dict(threadId="fresh", turn=dict(id="turn", status="completed")))
        sys.stdin.read()
        break
"""


class Handler(Endpoint):
    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1))
        if op == "claim" and hub.index == len(hub.done) and hub.index < len(CASES):
            key = CASES[hub.index]
            hub.index += 1
            runtime, harness = dict(legacy=("gemini", "antigravity"),
                                    crossed=("pi", "codex")).get(key, ("pi", "pi"))
            config = dict(runtime=runtime, harness=harness, model="synthetic")
            attempt = dict(id=key, bot="bot-" + key, config=config, prompt=key, lease_seconds=120)
            if key in ("clean", "tool"):
                attempt.update(ready_runtimes=["codex"], fallback_models=[
                    dict(runtime="codex", harness="codex", model="fixture")])
            else:
                attempt["start_reservation_seconds"] = 180
            return self.answer(dict(attempt=attempt))
        if op == "start-place":
            hub.places.append(aid)
            return self.answer(dict(reserved=True))
        if op == "started":
            hub.starts.append(aid)
        if op == "events":
            hub.rows[aid].extend(body["events"])
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "complete":
            hub.done[aid] = body
            hub.children[aid] = (hub.root / "children").read_text().splitlines()
            if len(hub.done) == len(CASES):
                hub.end.set()
        self.answer({})


with tempfile.TemporaryDirectory(prefix="runner-rattle-pair-", dir="/tmp") as tmp, \
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    root = server.root = Path(tmp)
    (root / "fake").mkdir()
    (root / "children").touch()
    for name in ("pi", "codex", "antigravity", "claude"):
        (root / "fake" / (name + ".py")).write_text(CHILD)
    (root / "runner.json").write_text(json.dumps(dict(runner_id="pair", capacity=1,
        url=f"http://127.0.0.1:{server.server_port}")))
    server.end = threading.Event()
    server.index = 0
    server.rows = {case: [] for case in CASES}
    server.done, server.children, server.places, server.starts = {}, {}, [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
        "--root", root, "--binary", sys.argv[1], "run"], stdout=subprocess.DEVNULL)
    try:
        assert server.end.wait(30), (proc.poll(), list(server.done), server.children, server.starts)
    finally:
        proc.terminate()
        assert proc.wait(timeout=12) == 0
        server.shutdown()
    assert not server.places and server.starts == ["clean", "tool"], (server.places, server.starts)
    db = root / "state-pair/runner.sqlite"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
        for key in ("legacy", "crossed"):
            assert not server.children[key]
            assert server.done[key]["outcome"] == "interrupted"
            rows = server.rows[key]
            assert [row["kind"] for row in rows] == ["diagnostic", "diagnostic"]
            assert rows[0]["payload"]["error_type"] == "runtime"
            assert "update the server" in rows[0]["payload"]["runner_error"]
            assert "execution interrupted" in rows[1]["payload"]["text"]
            phase, completion = state.execute("SELECT phase,completion FROM attempts WHERE id=?", (key,)).fetchone()
            assert phase == "synced" and json.loads(completion)["outcome"] == "interrupted"
    clean, tool = server.done["clean"], server.done["tool"]
    assert server.children["clean"] == ["pi", "codex"], server.children
    assert clean["outcome"] == "completed" and clean["fallback"] == "codex" and clean["text"] == "fallback reply"
    assert server.children["tool"] == ["pi", "codex", "pi"]
    assert tool["outcome"] == "failed" and not tool.get("fallback")
    assert any(row["kind"] == "tool" for row in server.rows["tool"])
    print("PASS two mismatches without allocation, company fallback before tool and no replay after tool")
