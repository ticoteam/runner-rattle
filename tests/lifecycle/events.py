"""Real event-stream socket beside hub requests in the fake harness."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
continue_stream = threading.Event()
end_stream = threading.Event()
connections = []
heartbeats = []
imports = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, doc):
        payload = json.dumps(doc).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def send_event(self, name, doc, serial):
        self.wfile.write(f"id: {serial}\r\nevent: {name}\r\ndata: ".encode())
        self.wfile.write(json.dumps(doc).encode() + b"\r\n\r\n")
        self.wfile.flush()

    def do_GET(self):
        if self.path.startswith("/api/v2/runners/me/events?"):
            connections.append((self.path, self.headers.get("Last-Event-ID")))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if len(connections) == 1:
                self.send_event("ready", dict(seq=8), 8)
                if continue_stream.wait(8):
                    self.send_event("runner", dict(kind="capacity"), 9)
                    self.send_event("runner", dict(kind="importers"), 10)
                    self.send_event("expired", {}, 10)
            else:
                self.send_event("ready", dict(seq=11, after=10), 11)
                end_stream.wait(8)
        elif self.path.endswith("/runners/importers"):
            imports.append(time.monotonic())
            self.respond({"importers": []})
        else:
            self.respond([])

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/runners/heartbeat"):
            heartbeats.append(time.monotonic())
            self.respond(dict(relay_hints_v1=True, voice_inputs_v1=True))
        else:
            self.respond({})


def wait(condition, seconds):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "event stream did not wake the request"
        time.sleep(0.02)


with tempfile.TemporaryDirectory(prefix="runner-rattle-stream-", dir="/tmp") as tmp:
    root = Path(tmp)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        config = dict(runner_id="sim", projects_dir="bots", url=f"http://127.0.0.1:{hub.server_port}",
                      synthetic_events=True, side_jobs=True)
        (root / "runner.json").write_text(json.dumps(config))
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                 stdout=subprocess.DEVNULL)
        try:
            wait(lambda: connections and heartbeats and imports, 8)
            time.sleep(0.45)
            beats, polls = len(heartbeats), len(imports)
            continue_stream.set()
            wait(lambda: len(heartbeats) > beats and len(imports) > polls, 4)
            wait(lambda: len(connections) > 1, 5)
            assert connections[:2] == [
                ("/api/v2/runners/me/events?kind=linux", None),
                ("/api/v2/runners/me/events?after=10&kind=linux", "10"),
            ]
        finally:
            child.terminate()
            child.wait(timeout=10)
            end_stream.set()
            hub.shutdown()
            thread.join(timeout=5)
        assert child.returncode == 0
print("Event stream woke heartbeat and importer reads, then resumed from the last cursor")
