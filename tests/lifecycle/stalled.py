"""Hold the runner's main thread inside a supervisor call during renewals."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import supervisor


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, value, status=200):
        payload = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/jobs/claim"):
            if self.server.claimed:
                self.answer({})
            else:
                self.server.claimed = True
                self.answer({"attempt": dict(id="turn", bot="fixture", prompt="pause",
                                             lease_seconds=60, config=dict(runtime="pi"))})
        elif self.path.endswith("/attempts/turn/renew"):
            if stalled.is_set():
                during_pause.append(body)
                if len(during_pause) == 1:
                    self.answer({}, 503)
                    return
                if len(during_pause) >= 3:
                    self.answer(dict(stop=True, stop_reason="synthetic stop"))
                    stopped.set()
                    return
            self.answer(dict(lease_seconds=60))
        elif self.path.endswith("/attempts/turn/events"):
            self.answer({"ack_seq": body["events"][-1]["seq"]})
        elif self.path.endswith("/attempts/turn/complete"):
            self.answer({})
            complete.set()
        elif self.path.endswith("/attempts/turn/inputs"):
            self.answer({"messages": []})
        else:
            self.answer({})


class Stalled(supervisor.Processes):
    def action(self, request):
        assert time.monotonic() < deadline, "stalled lease exercise timed out"
        frame = None
        if request["op"] == "out":
            frame = json.loads(request["encoded"]) if "encoded" in request else request["frame"]
        if isinstance(frame, dict) and frame.get("type") == "prompt":
            result = super().action(request)
            prompts.append(request["id"])
            stalled.set()
            assert stopped.wait(5), "no independent renewals during the stalled supervisor call"
            stalled.clear()
            return result
        if complete.is_set():
            self.stopping = True
        return super().action(request)


stalled = threading.Event()
stopped = threading.Event()
complete = threading.Event()
during_pause = []
prompts = []
supervisor.Processes = Stalled
deadline = time.monotonic() + 15
with tempfile.TemporaryDirectory(prefix="runner-rattle-lease-", dir="/tmp") as tmp:
    root = Path(tmp)
    (root / "fake").mkdir()
    (root / "fake" / "pi.py").write_text("""
import json, sys
for line in sys.stdin:
    if json.loads(line).get('type') == 'abort':
        print(json.dumps(dict(type='agent_settled', aborted=True)), flush=True)
""")
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.claimed = False
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        cfg = dict(runner_id="sim", projects_dir="projects", synthetic_renew_ms=75,
                   url=f"http://127.0.0.1:{server.server_port}")
        (root / "runner.json").write_text(json.dumps(cfg))
        sys.argv = [sys.argv[0], "--root", tmp, "--binary", str(Path(sys.argv[1]).resolve()), "run"]
        try:
            assert supervisor.main() == 0 and complete.is_set()
            assert len(prompts) == 1 and stopped.is_set(), "the test must actually block the one Pi prompt"
            assert len(during_pause) >= 3 and all(row == {} for row in during_pause)
        finally:
            server.shutdown()
            worker.join(timeout=5)
print("Lease worker renewed through a blocked supervisor and a transient refusal")
