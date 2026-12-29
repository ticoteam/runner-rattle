"""Observe grant handback during synchronous local work and fresh admission."""
from http.server import HTTPServer, BaseHTTPRequestHandler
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

binary, case = Path(sys.argv[1]).resolve(), sys.argv[2]
waiting = {"waiting": "pre-start requirements"}
places, starts, outcomes, spawns, renews = [], [], [], [], []
released, finished, complete = threading.Event(), threading.Event(), threading.Event()
drain = threading.Event()
statuses, results = [], []
origin = time.monotonic()
deadline = origin + 15


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, body, status=200):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        op = self.path.split("/")[-1]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1, start_places=True))
        if op == "claim" and not self.server.offered:
            self.server.offered = time.monotonic()
            return self.answer(dict(attempt=dict(id="one", bot="demo", prompt="example",
                config=dict(runtime="claude"), start_reserved=True, start_reservation_seconds=180,
                lease_seconds=15 if case == "expired" else 90)))
        if op == "renew":
            renews.append((body, finished.is_set()))
            return self.answer(dict(lease_seconds=90))
        if op == "start-place":
            places.append((body, finished.is_set(), time.monotonic()-self.server.offered))
            if body == waiting:
                released.set()
                if case == "refusal":
                    return self.answer(dict(error=dict(code="refused")), 409)
                return self.answer(dict(reserved=False, stop=case == "stop"))
            if case == "regrant":
                drain.set()
                return self.answer(dict(reserved=False))
            return self.answer(dict(reserved=True))
        if op == "started":
            starts.append((body, finished.is_set()))
        if op == "events":
            statuses.extend(row["payload"] for row in body["events"] if row["kind"] == "status")
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "complete":
            results.append(body)
            outcomes.append((body["outcome"], finished.is_set()))
            complete.set()
        self.answer({})


class Busy(supervisor.Processes):
    def action(self, req):
        assert time.monotonic() < deadline, (places, starts, outcomes)
        if req["op"] == "spawn":
            spawns.append((req["id"], finished.is_set()))
        if req["op"] == "sqlite" and req["statements"][0][0] == "insert":
            result = super().action(req)
            if case == "fast":
                time.sleep(.08)
            elif case != "expired":
                assert released.wait(5), "no release during preparation"
                time.sleep(.08)
            finished.set()
            return result
        if complete.is_set() or drain.is_set():
            self.stopping = True
        return super().action(req)


supervisor.Processes = Busy
with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
        HTTPServer(("127.0.0.1", 0), Handler) as server:
    root = Path(tmp)
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text("""
import json, sys
for line in sys.stdin:
    if json.loads(line)['type'] == 'user':
        print(json.dumps(dict(type='result', result='fixture', is_error=False)), flush=True)
        break
""")
    server.offered = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cfg = dict(runner_id="grace", projects_dir="projects", synthetic_renew_ms=10000 if case=="expired" else 250,
               url=f"http://127.0.0.1:{server.server_port}")
    (root / "runner.json").write_text(json.dumps(cfg))
    sys.argv = [sys.argv[0], "--root", tmp, "--binary", str(binary), "run"]
    try:
        assert supervisor.main() == 0
        expected = dict(stop="interrupted", regrant="interrupted", refusal="failed", expired="failed").get(case, "completed")
        assert outcomes == [(expected, True)], (case, outcomes)
        if case in ("fast", "expired"):
            assert not places, places
        else:
            assert places[0][:2] == (waiting, False) and places[0][2] >= 1.5, places
            assert sum(row == ({}, False) for row in renews) >= 2, renews
            assert [p[:2] for p in places[1:]] == ([({}, True)] if case in ("slow", "regrant") else []), places
        if case == "regrant":
            assert drain.is_set() and results[0]["yielded"]
            assert len([row for row in statuses if row.get("planned_drain") and row.get("yielded")]) == 1
        if expected == "completed":
            assert len(spawns) == len(starts) == 1 and spawns[0][1] and starts[0][1]
            assert starts[0][0]["thread_id"] and "harness_allocated" not in starts[0][0]
        else:
            assert not starts and not spawns, (starts, spawns)
        print("Preparation", case, places, outcomes, len(renews), "renewals")
    finally:
        server.shutdown()
        thread.join(5)
