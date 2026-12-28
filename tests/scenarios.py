"""Cross the full hub and fake-child boundary for retry, fallback and lease cases."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

PI = """
import json, sys
def emit(**kw):
    print(json.dumps(kw), flush=True)
count = 0
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] == "abort":
        emit(type="agent_settled", aborted=True)
    if req["type"] != "prompt":
        continue
    count += 1
    prompt = req["message"]
    if prompt == "lost":
        continue
    if prompt in ("limited", "tool-limited"):
        if prompt == "tool-limited":
            emit(type="tool_execution_start", toolName="test")
        emit(type="message_end", message={"role":"assistant", "stopReason":"error", "errorMessage":"usage limit"})
    else:
        if prompt == "flood":
            for i in range(1100):
                emit(type="message_update", assistantMessageEvent={"type":"text_delta", "delta":f"[fragment:{i:04d}]|"})
        emit(type="message_end", message={"role":"assistant", "content":str(count)})
    emit(type="agent_settled")
"""

CLAUDE = """
import json, sys
for line in sys.stdin:
    print(json.dumps({"type":"result", "result":"fallback reply", "is_error":False}), flush=True)
    break
"""


class Scenario(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = self.path[8:]
        hub = self.server
        if path == "runners/heartbeat":
            self.answer({"turns_at_once": 2})
        elif path == "jobs/claim":
            if hub.next >= len(hub.prompts) or (hub.next < 6 and len(hub.done) < hub.next):
                self.answer({})
                return
            n = hub.next
            hub.next += 1
            config = dict(runtime="pi", model="first" if n < 2 else "second",
                          fallback=dict(harness="claude", model="synthetic"))
            attempt = dict(id=f"t{n}", bot=f"bot{max(0,n-2)}", thread_id=f"thread{max(0,n-2)}",
                           config=config, prompt=hub.prompts[n], lease_seconds=90)
            self.answer(dict(attempt=attempt))
        elif path.endswith("/events"):
            aid = path.split("/")[1]
            if aid == "t5" and not hub.blocked:
                hub.blocked = True
                time.sleep(0.25)
            for row in data["events"]:
                old = hub.events.setdefault(aid, {}).setdefault(row["seq"], row)
                if old != row:
                    hub.errors.append("different repeated event")
            self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        elif path.endswith("/complete"):
            aid = path.split("/")[1]
            if list(hub.events.get(aid, {})) != list(range(1, data["last_seq"] + 1)):
                hub.errors.append("sequence gap")
            hub.done[aid] = data
            self.answer({})
            if len(hub.done) == len(hub.prompts):
                hub.finished.set()
        elif path.endswith("/renew"):
            if path == "attempts/t6/renew":
                hub.lost = time.monotonic()
                self.answer({"error": {"code": "stale_lease"}}, 409)
            else:
                self.answer({"lease_seconds": 90})
        elif path == "attempts/t6/inputs" and hub.lost and time.monotonic() - hub.lost > 0.25:
            hub.errors.append("requested input after lease loss")
            self.answer({})
        else:
            self.answer({})


def cases(root, binary):
    fake = root / "fake"
    fake.mkdir()
    (fake / "pi.py").write_text(PI)
    (fake / "claude.py").write_text(CLAUDE)
    with ThreadingHTTPServer(("127.0.0.1", 0), Scenario) as server:
        server.done, server.events, server.errors = {}, {}, []
        server.blocked, server.lost = False, False
        server.next = 0
        server.finished = threading.Event()
        server.prompts = ["warm", "warm", "changed", "limited", "tool-limited", "flood", "lost"]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        fixture = dict(url=f"http://127.0.0.1:{server.server_port}", runner_id="scenario",
                       token="synthetic", projects_dir="projects", keep_warm=True, capacity=2)
        (root / "runner.json").write_text(json.dumps(fixture))
        cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "supervisor.py"),
               "--root", root, "--binary", binary, "run"]
        child = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
        try:
            assert server.finished.wait(65), ("missing completions", sorted(server.done), child.poll())
            child.terminate()
            child.wait(timeout=10)
            assert child.returncode == 0
            assert not server.errors
            done = server.done
            assert [done[f"t{i}"]["text"] for i in range(3)] == ["1", "2", "1"]
            assert done["t3"]["outcome"] == "completed" and done["t3"]["text"] == "fallback reply"
            assert done["t3"]["fallback"] == "claude"
            assert done["t4"]["outcome"] == "failed" and "fallback" not in done["t4"]
            assert server.blocked
            received = list(server.events["t5"].values())
            database = root / "state-scenario" / "runner.sqlite"
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                durable = [dict(seq=n, kind=k, payload=json.loads(p)) for n, k, p in db.execute(
                    "SELECT seq,kind,payload FROM events WHERE attempt_id='t5' ORDER BY seq")]
            assert durable == received and len(durable) == done["t5"]["last_seq"]
            deltas = [r["payload"]["text"] for r in received if r["kind"] == "delta"]
            assert all(part.endswith("|") and len(part.encode()) <= 16*1024 for part in deltas)
            expected = "".join(f"[fragment:{i:04d}]|" for i in range(1100))
            assert len(expected.encode()) == 17600 > 16 * 1024
            assert "".join(deltas) == expected
            assert server.lost and done["t6"]["outcome"] == "interrupted"
            print("Warm handoff, config eviction, fallback, tool fence, backpressure and lost lease passed")
        finally:
            server.shutdown()
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        cases(Path(temp), Path(sys.argv[1]).resolve())
