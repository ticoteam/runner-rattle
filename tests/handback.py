"""Resolve a pending start before handing back, including a lost answer."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from restart import Endpoint

assert __debug__
binary = Path(sys.argv[1]).resolve()
adapter = Path(__file__).resolve().parents[1] / "supervisor.py"


class Hub(Endpoint):
    def error_reply(self, status, detail):
        body = json.dumps(dict(error=dict(code="validation", detail=detail))).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def refuse(self, code):
        body = json.dumps(dict(error=dict(code=code, detail="fixture"))).encode()
        self.send_response(409)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        h = self.server
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/heartbeat"):
            h.alive.set()
            return self.answer(dict(turns_at_once=1, start_places=True))
        if self.path.endswith("/jobs/claim"):
            if h.mode == "lost_claim":
                h.claims.append((self.headers["Idempotency-Key"], data))
                if len(h.claims) == 1:
                    h.entered.set()
                    assert h.release.wait(10)
                    return self.error_reply(503, "no answer")
                if len(h.claims) == 2:
                    return self.answer(dict(attempt=dict(id="demo", bot="demo", start_reserved=True)))
                return self.answer({})
            if not h.claimed:
                h.claimed = True
                attempt = dict(id="demo", bot="demo", lease_seconds=120, start_reserved=True,
                               start_reservation_seconds=180, prompt="demo", config=dict(runtime="claude"))
                lease = dict(confirmed_at_ms=1, run_seconds=180, draining=False)
                return self.answer(dict(attempt=attempt, burst_lease=lease))
            if h.completed:
                h.extra_claims += 1
        elif self.path.endswith("/start-place"):
            h.places += 1
            return self.answer(dict(reserved=True))
        elif self.path.endswith("/started"):
            h.starts.append((self.headers["Idempotency-Key"], data))
            h.entered.set()
            assert h.release.wait(15)
            if h.mode == "ambiguous" and len(h.starts) == 1:
                self.close_connection = True
                return
            if h.mode in ("burst_draining", "payer_wait", "start_wait"):
                return self.refuse(h.mode)
            return self.answer(dict(started=True))
        elif self.path.endswith("/events"):
            rows = json.loads(data)["events"]
            if h.mode == "lost_claim":
                h.batches.append(rows)
                if len(h.batches) == 1:
                    return self.error_reply(422, "body.events.0.payload.planned_drain: Extra inputs are not permitted")
            h.events.extend(rows)
            return self.answer(dict(ack_seq=rows[-1]["seq"]))
        elif self.path.endswith("/complete"):
            h.completed.append(json.loads(data))
        return self.answer({})


def run(root, server, mode):
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(r"""
import json, os, sys
from pathlib import Path
for line in sys.stdin:
    if json.loads(line)["type"] == "user":
        with (Path(os.environ["HOME"]) / "actions").open("a") as f:
            f.write("acted\n")
        print(json.dumps(dict(type="result",result="once",is_error=False)),flush=True)
""")
    # These cases settle an in-flight start during a graceful TERM drain.
    (root / "runner.json").write_text(json.dumps(dict(runner_id="demo", capacity=1, stop_drain=True,
        projects_dir="projects", url=f"http://127.0.0.1:{server.server_port}", token="synthetic")))
    cmd = [sys.executable, adapter, "--root", root, "--binary", binary, "run"]
    server.mode, server.claimed = mode, False
    server.entered, server.release, server.alive = Event(), Event(), Event()
    server.events, server.starts, server.completed = [], [], []
    server.claims, server.batches = [], []
    server.places = server.extra_claims = 0
    Thread(target=server.serve_forever, daemon=True).start()
    stop = mode in ("accepted", "start_wait", "ambiguous")
    db = root / "state-demo/runner.sqlite"

    def current():
        with closing(sqlite3.connect(db)) as conn:
            return conn.execute("SELECT phase, completion FROM attempts WHERE id='demo'").fetchone()

    worker = subprocess.Popen(cmd, stdout=subprocess.DEVNULL)
    try:
        assert server.entered.wait(10), mode
        if mode == "lost_claim":
            worker.terminate()
            time.sleep(.3)
            assert worker.poll() is None and current() is None
            server.release.set()
            assert worker.wait(timeout=15) == 0
            first, replay = server.claims
            assert first[0] and first == replay
            assert server.places == 0 and not server.starts and not (root / "actions").exists()
            (old,), (accepted,) = server.batches
            assert old["kind"] == "status" and old["seq"] == 1
            assert old["payload"].pop("planned_drain") is True
            assert old == accepted and accepted["payload"]["yielded"]
            result, = server.completed
            assert result["outcome"] == "interrupted" and result["yielded"] and result["last_seq"] == 1
            phase, saved = current()
            assert phase == "synced" and json.loads(saved)["yielded"]
            print("PASS lost claim replay on stop, identical bytes and key, single hand-back after 422", flush=True)
            return
        if stop:
            worker.terminate()
            time.sleep(.3)
            assert current() == ("claimed", None) and worker.poll() is None
            assert not server.completed
        assert not (root / "actions").exists() and server.places == 0
        server.release.set()
        if not stop:
            deadline = time.monotonic() + 12
            while current()[0] not in ("synced", "historical"):
                assert time.monotonic() < deadline and worker.poll() is None, mode
                time.sleep(.05)
            time.sleep(.4)
            worker.terminate()
        assert worker.wait(timeout=15) == 0
        assert len(server.starts) == (2 if mode == "ambiguous" else 1)
        assert server.starts[0][0] == "started:demo" and len(set(server.starts)) == 1
        payload = json.loads(server.starts[0][1])
        assert payload["thread_id"] and "harness_allocated" not in payload
        if mode == "payer_wait":
            assert current() == ("historical", None)
            assert not server.completed and not (root / "actions").exists()
            # Restore the SQL state at the journal-to-database crash boundary.
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE attempts SET phase='claimed' WHERE id='demo'")
            server.alive.clear()
            worker = subprocess.Popen(cmd, stdout=subprocess.DEVNULL)
            assert server.alive.wait(10) and current() == ("historical", None)
            worker.terminate()
            assert worker.wait(timeout=10) == 0 and not server.completed
        else:
            result, = server.completed
            assert current()[0] == "synced" and result["last_seq"] == len(server.events)
            yielded = [r["payload"] for r in server.events if r["kind"] == "status" and "yielded" in r["payload"]]
            if mode in ("accepted", "ambiguous"):
                assert (root / "actions").read_text().splitlines() == ["acted"]
                assert result["outcome"] == "completed" and result["text"] == "once" and not yielded
            else:
                assert not (root / "actions").exists()
                assert result["outcome"] == "interrupted" and result["yielded"] is True
                assert len(yielded) == 1 and yielded[0]["planned_drain"] is True
                assert not server.extra_claims
    finally:
        server.release.set()
        if worker.poll() is None:
            worker.terminate()
            worker.wait(timeout=10)
        server.shutdown()
    print("Held start settled", mode, flush=True)


for mode in ("lost_claim", "payer_wait", "burst_draining", "start_wait", "accepted", "ambiguous"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as scratch, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        run(Path(scratch), server, mode)
