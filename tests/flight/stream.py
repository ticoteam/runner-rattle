"""Opt-in, disposable synthetic frame capture. No trace contents go to CI logs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import closing
import sqlite3
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread

assert __debug__
binary = Path(sys.argv[1]).resolve()
host = Path(__file__).resolve().parents[2] / "supervisor.py"
marker = "synthetic-示例+canary"
fake = r'''
from pathlib import Path
import base64, json, os, sys
marker = "synthetic-示例+canary"
captures = Path(os.environ["HOME"]) / "state-capture" / "captures"
for line in sys.stdin:
    data = json.loads(line)
    if data["type"] != "prompt":
        continue
    if marker in data["message"]:
        assert (captures/"on.ndjson").stat().st_mode & 0o777 == 0o600
        print(json.dumps(dict(type="fixture", extra=[marker, base64.b64encode(marker.encode()).decode()],
                              nested=[dict(code="a671234b ab78", keep=[671234, True, None])])), flush=True)
        print("unparsed " + marker, flush=True)
        print("x"*5000001, flush=True)
    else:
        assert not (captures/"off.ndjson").exists()
    print(json.dumps(dict(type="message_end", message=dict(role="assistant",
          content="fixture done 671234 ab78 6712349"))), flush=True)
    print('{"type":"agent_settled"}', flush=True)
'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, data, status=200):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        try:
            self.post(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        except Exception as error:
            self.server.failure = error
            self.server.done.set()
            self.close_connection = True

    def post(self, data):
        h = self.server
        if self.path.endswith("/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/claim") and h.n < 2 and h.n == len(h.ends):
            name = ["on", "off"][h.n]
            h.n += 1
            return self.answer(dict(attempt=dict(id=name, bot=name, prompt=marker if name == "on" else "skip",
                redact_values=[marker], synthetic_code_masks=["671234"],
                config=dict(runtime="pi", capture_stream=name, synthetic_login_masks=["ab78"]), lease_seconds=90)))
        if self.path.endswith("/capture"):
            assert self.path.endswith("/on/capture") and self.headers["Idempotency-Key"] == "capture:on"
            assert not h.captured and data["provider"] == "pi"
            assert data["truncated"] and data["dropped_bytes"] > 5_000_000
            assert len(data["frames"].encode()) <= 5_100_000 and marker not in data["frames"]
            rows = list(map(json.loads, data["frames"].splitlines()))
            assert rows[0]["dir"] == "start" and rows[0]["provider"] == "pi"
            assert rows[1]["dir"] == "out" and rows[1]["frame"]["message"] == "••••"
            assert rows[2]["dir"] == "in" and rows[2]["frame"]["extra"] == ["••••"]*2
            assert rows[2]["frame"]["nested"] == [dict(code="a••••b ••••", keep=[671234, True, None])]
            assert rows[3]["frame"] == "unparsed ••••"
            assert rows[4]["dir"] == "skipped" and rows[4]["bytes"] == data["dropped_bytes"]
            assert rows[-1]["frame"]["type"] == "agent_settled"
            assert [r["ms"] for r in rows] == sorted(r["ms"] for r in rows)
            h.captured = True
            return self.answer({}, 404)
        if self.path.endswith("/events"):
            assert "ab78" not in str(data) and "671234 " not in str(data)
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            assert h.captured and data["outcome"] == "completed" and "frames" not in data
            assert data["text"] == "fixture done •••• •••• 6712349"
            h.ends.append(self.path.split("/")[-2])
            self.answer({})
            if len(h.ends) == 2:
                h.done.set()
            return
        self.answer({})


def exercise(root, h):
    h.n, h.ends, h.captured, h.failure, h.done = 0, [], False, None, Event()
    (root/"fake").mkdir()
    (root/"fake/pi.py").write_text(fake)
    traces = root/"state-capture/captures"
    traces.mkdir(parents=True)
    for name in ("old.ndjson", "unrelated"):
        (traces/name).touch()
        os.utime(traces/name, (1000, 1000))
    (traces/"link.ndjson").symlink_to(traces/"unrelated")
    (root/"runner.json").write_text(json.dumps(dict(runner_id="capture", capacity=1, projects_dir="projects",
        url=f"http://127.0.0.1:{h.server_port}")))
    Thread(target=h.serve_forever, daemon=True).start()
    proc = subprocess.Popen([sys.executable, host, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)
    try:
        assert h.done.wait(45)
        if h.failure: raise h.failure
        assert h.ends == ["on", "off"]
        assert sorted(p.name for p in traces.iterdir()) == ["link.ndjson", "unrelated"]
    finally:
        proc.terminate()
        assert proc.wait(timeout=10) == 0
    db = root / "state-capture/runner.sqlite"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
        receipts = state.execute("SELECT payload,completion FROM attempts").fetchall()
        assert len(receipts) == 2
        for claim, completion in receipts:
            assert all(key not in claim for key in ("synthetic_code_masks", "synthetic_login_masks", "redact_values"))
            assert json.loads(completion)["text"] == "fixture done •••• •••• 6712349"
        events = state.execute("SELECT payload FROM events").fetchall()
        assert events and all("ab78" not in row and "671234 " not in row for row, in events)


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        try:
            exercise(Path(tmp), server)
        finally:
            server.shutdown()
print("PASS private frame capture, masks, oversize skip, opt-out and nonfatal refusal")
