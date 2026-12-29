"""Assignment outages, deferred delivery and recovery with no duplicate worker."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
from restart import Endpoint, PI

assert __debug__


class Outage(Endpoint):
    def unavailable(self):
        self.send_response(503)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_GET(self):
        h = self.server
        h.order.append(("GET", self.path))
        if self.path.endswith("runners/assignments"):
            h.reads += 1
            if h.reads == 1 or h.restarted:
                return self.unavailable()
            if h.reads == 2:
                # A malformed 200 response must not count as an empty assignment.
                return self.answer(dict(unknown=True))
            h.loaded = True
        self.answer([])

    def do_POST(self):
        h = self.server
        h.order.append(("POST", self.path))
        path = self.path[8:]
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if path in ("runners/heartbeat", "jobs/claim") and not h.loaded:
            h.premature = True
        if path == "runners/heartbeat":
            h.recent = json.loads(raw)["readiness"].get("recent_errors")
            return self.answer(dict(turns_at_once=1))
        if path == "runners/errors":
            h.errors.append(json.loads(raw))
            self.send_error(404)
            return
        if path == "jobs/claim" and not h.claimed:
            h.claimed = True
            return self.answer(dict(attempt=dict(id="job", bot="demo", prompt="synthetic",
                                                  config=dict(runtime="pi"), lease_seconds=90)))
        if path == "attempts/job/started":
            h.starts += 1
        if path == "attempts/job/events":
            data = json.loads(raw)["events"]
            h.events.extend(data)
            return self.answer(dict(ack_seq=data[-1]["seq"]))
        if path == "attempts/job/complete":
            h.posts.append((self.headers.get("Idempotency-Key"), raw))
            if not h.restarted:
                h.failed.set()
                return self.unavailable()
            self.answer({})
            h.delivered.set()
            return
        self.answer({})


def check(root, h):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    (root / "append").touch()
    settings = dict(url=f"http://127.0.0.1:{h.server_port}", runner_id="offline", capacity=1,
                    token="synthetic", projects_dir="projects")
    (root / "runner.json").write_text(json.dumps(settings))
    cmd = [sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
           "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"]
    h.events, h.posts = [], []
    h.order = []
    h.errors, h.recent = [], []
    store = root / "state-offline"
    store.mkdir(mode=0o700)
    for i, line in enumerate(["41 src/engine.rt", "41 src/engine.rt", "18 /fixture/dependency.rs",
                               "2 src/../outside.rt", "74 src/json.rt"]):
        (store / f"fault-{i}").write_text(line + "\n")
    h.failed, h.delivered = Event(), Event()
    h.starts = h.reads = 0
    h.restarted = h.claimed = h.premature = False
    Thread(target=h.serve_forever, daemon=True).start()
    for restart in [False, True]:
        h.restarted = restart
        h.loaded = False
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
        try:
            wait = h.delivered if restart else h.failed
            assert wait.wait(15), (restart, h.reads, h.starts, proc.poll())
            proc.terminate()
            out, _ = proc.communicate(timeout=10)
            assert proc.returncode == 0
            summary = json.loads(out)
            assert summary.get("pending_uploads", 0) == int(not restart)
            assert summary["finished"] == int(restart)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
        db = root / "state-offline/runner.sqlite"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            phase, answer = connection.execute("SELECT phase, completion FROM attempts WHERE id='job'").fetchone()
        assert phase == ("synced" if restart else "uploading")
        assert {k: v for k, v in json.loads(answer).items()
                if k not in ("thread_id", "error")} == json.loads(h.posts[-1][1])
        assert json.loads(answer)["text"] == "onetwo"
        assert h.starts == 1 and not h.premature
    assert len(h.posts) >= 3 and len(set(h.posts)) == 1
    assert h.order[:2] == [("POST", "/api/v2/runners/errors"), ("GET", "/api/v2/runners/assignments")], h.order[:2]
    assert h.errors == [dict(version="dev", panics=[dict(file="src/engine.rt", line=41),
                         dict(file="", line=0), dict(file="src/json.rt", line=74)])]
    assert not list(store.glob("fault-*"))
    assert h.recent and h.recent[0].endswith("Z assignments failed (503)")
    assert h.posts[0][0] == "complete:job" and h.reads >= 4
    assert [e["seq"] for e in h.events] == list(range(1, json.loads(answer)["last_seq"]+1))
    assert (root / "starts").read_text().count("started") == 1


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
    with ThreadingHTTPServer(("127.0.0.1", 0), Outage) as hub:
        try:
            check(Path(folder), hub)
        finally:
            hub.shutdown()
print("Recovered through malformed assignments and HTTP 503, one worker and one durable completion key")
