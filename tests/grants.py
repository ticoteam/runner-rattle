"""Revalidate grants after refusal, distinguishing a drain from a held login."""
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


class Grants(Endpoint):
    def refuse(self, status, code):
        body = json.dumps(dict(error=dict(code=code, message="computer busy: memory"))).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        h = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        op = self.path.split("/")[-1]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1, start_places=True))
        if op == "claim" and not h.sent:
            h.sent = True
            config = dict(runtime="pi", harness="pi", model="fixture")
            if not h.drain:
                config.update(primary_held="2099-01-01T00:00:00Z", fallback=dict(harness="claude", model="other"))
            return self.answer(dict(attempt=dict(id="grant", bot="demo", prompt="test", config=config,
                                                  lease_seconds=120, start_reservation_seconds=180)))
        if op == "start-place":
            h.calls.append("place")
            if h.mode == "initial" or (h.mode == "renewed" and h.starts):
                h.parked.set()
                return self.answer(dict(reserved=False, waiting="computer busy: memory"))
            if h.mode == "pressure" and h.calls == ["place", "started", "place"]:
                return self.answer(dict(reserved=False, waiting="computer busy: memory"))
            if h.mode == "unavailable":
                return self.refuse(400, "invalid")
            return self.answer(dict(reserved=True))
        if op == "started":
            h.calls.append("started")
            h.starts.append((self.headers["Idempotency-Key"], raw))
            if h.mode == "pressure" and len(h.starts) == 2:
                return self.answer(dict(started=True))
            return self.refuse(409, "start_wait")
        if op == "events":
            events = json.loads(raw)["events"]
            h.rows.extend(events)
            return self.answer(dict(ack_seq=events[-1]["seq"]))
        if op == "complete":
            h.results.append(json.loads(raw))
            h.done.set()
        self.answer({})


def exercise(binary, mode):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-grants-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Grants) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text("from pathlib import Path\n(Path.home() / 'wrong').touch()\n")
        (root / "fake/claude.py").write_text("""
import json, os, sys
from pathlib import Path
with (Path(os.environ["HOME"]) / "allocated").open("a") as log:
    print("spawn", file=log)
assert json.loads(sys.stdin.readline())["type"] == "user"
print(json.dumps(dict(type="result", result="once", is_error=False)), flush=True)
""")
        (root / "runner.json").write_text(json.dumps(dict(runner_id="grants", capacity=1,
            url=f"http://127.0.0.1:{hub.server_port}")))
        hub.mode, hub.sent, hub.drain = mode, False, mode in ("initial", "renewed")
        hub.parked, hub.done = Event(), Event()
        hub.calls, hub.results, hub.rows, hub.starts = [], [], [], []
        Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
            "--root", root, "--binary", binary, "run"], stdout=subprocess.DEVNULL)
        try:
            if hub.drain:
                assert hub.parked.wait(10), (mode, hub.calls)
                since = time.monotonic()
                proc.terminate()
                assert hub.done.wait(8), (mode, hub.calls)
                print("handback after stop", mode, round(time.monotonic() - since, 3), flush=True)
            else:
                assert hub.done.wait(35), (mode, hub.calls, proc.poll())
                proc.terminate()
            assert proc.wait(timeout=10) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            hub.shutdown()
        result, = hub.results
        print("grant", mode, hub.calls, result["outcome"], flush=True)
        assert [r["seq"] for r in hub.rows] == list(range(1, result["last_seq"] + 1))
        db = root / "state-grants/runner.sqlite"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
            assert state.execute("SELECT phase,ack FROM attempts WHERE id='grant'").fetchone() == (
                "synced", result["last_seq"])
        assert not (root / "wrong").exists()
        if hub.starts:
            assert len({body for _, body in hub.starts}) == 1
            assert [key for key, _ in hub.starts] == [
                "started:grant" + (f":{i}" if i else "") for i in range(len(hub.starts))]
        if mode == "pressure":
            assert hub.calls == ["place", "started", "place", "place", "started"]
            assert result["outcome"] == "completed" and result["fallback"] == "claude" and result["text"] == "once"
            assert (root / "allocated").read_text().splitlines() == ["spawn"]
            return
        assert not (root / "allocated").exists() and not result.get("fallback")
        if mode == "unavailable":
            assert hub.calls == ["place"] and result["outcome"] == "failed" and result["limited"]
            return
        assert result["outcome"] == "interrupted" and not result.get("limited")
        if mode == "refused":
            assert hub.calls == ["place", "started"] * 5 and not result.get("yielded")
        else:
            assert len(hub.starts) == int(mode == "renewed")
            assert result["yielded"] and sum(bool(r["payload"].get("planned_drain")) for r in hub.rows) == 1


for case in ("initial", "renewed", "pressure", "refused", "unavailable"):
    exercise(sys.argv[1], case)
