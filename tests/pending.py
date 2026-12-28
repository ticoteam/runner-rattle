"""Maintain the lease while an output-complete attempt awaits acceptance."""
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
from restart import Endpoint, PI

assert __debug__
clock = time.monotonic


class Hub(Endpoint):
    def do_POST(self):
        h = self.server
        data = self.rfile.read(int(self.headers["Content-Length"]))
        route = self.path.removeprefix("/api/v2/")
        if route == "jobs/claim" and not h.claimed:
            h.claimed = clock()
            return self.answer(dict(attempt=dict(id="hold", bot="demo", lease_seconds=90,
                prompt="finish", config=dict(runtime="pi"))))
        if route == "attempts/hold/started":
            h.starts += 1
        elif route == "attempts/hold/events":
            h.rows.extend(json.loads(data)["events"])
            return self.answer(dict(ack_seq=h.rows[-1]["seq"]))
        elif route == "attempts/hold/renew":
            h.renewals.append((clock(), json.loads(data)))
            if not h.timeout and h.waiting.is_set():
                assert h.synced.wait(6)
                self.answer(dict(stop=True))
                h.late_reply.set()
                return
            return self.answer(dict(lease_seconds=90))
        elif route == "attempts/hold/complete":
            h.calls.append((self.headers.get("Idempotency-Key"), data))
            if len(h.calls) == 1:
                h.entered = clock()
                h.waiting.set()
                if h.timeout:
                    # No accepted result and no response to the first request.
                    # The second request must use the same serialized body.
                    h.retry.wait(20)
                    self.close_connection = True
                    return
            h.retry.set()
            if not h.release.wait(20):
                self.close_connection = True
                return
            h.accepted.append(clock())
        self.answer({})


def exercise(root, h, timeout):
    h.timeout = timeout
    h.claimed = h.starts = 0
    h.renewals, h.calls, h.rows, h.accepted = [], [], [], []
    h.waiting, h.retry, h.release = Event(), Event(), Event()
    h.synced, h.late_reply = Event(), Event()
    Thread(target=h.serve_forever, daemon=True).start()
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    (root / "append").touch()
    config = dict(url=f"http://127.0.0.1:{h.server_port}", runner_id="hold", capacity=1,
                  token="synthetic", projects_dir="projects")
    if not timeout:
        config["synthetic_renew_ms"] = 250
    interval = config.get("synthetic_renew_ms", 10_000) / 1000
    (root / "runner.json").write_text(json.dumps(config))
    worker = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
        "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"], stdout=subprocess.DEVNULL)

    def state():
        path = root / "state-hold/runner.sqlite"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT phase,completion FROM attempts WHERE id='hold'").fetchone()

    try:
        assert h.waiting.wait(10) and worker.poll() is None
        phase, raw = state()
        assert phase == "uploading" and json.loads(raw)["text"] == "onetwo"
        assert h.calls[0][0] == "complete:hold"
        result = json.loads(h.calls[0][1])
        assert result["outcome"] == "completed" and result["text"] == "onetwo"
        assert [row["seq"] for row in h.rows] == list(range(1, result["last_seq"] + 1))
        assert h.retry.wait(16)
        until = clock() + interval + 2
        while not any(at > h.entered for at, _ in h.renewals):
            assert clock() < until and worker.poll() is None, "renewal ended before acceptance"
            time.sleep(.02)
        assert not h.accepted and all(body == {} for _, body in h.renewals)
        assert state()[0] == "uploading"
        assert h.calls == [h.calls[0]] * (2 if timeout else 1)
        h.release.set()
        until = clock() + 4
        while state()[0] != "synced":
            assert clock() < until and worker.poll() is None
            time.sleep(.02)
        end = clock()
        if not timeout:
            # Take the registration out of service before the reply arrives.
            time.sleep(.1)
            h.synced.set()
            assert h.late_reply.wait(2), "client abandoned the accepted renewal"
            phase, saved = state()
            assert phase == "synced" and json.loads(saved)["outcome"] == "completed"
        time.sleep(interval + .4)
        assert worker.poll() is None and h.starts == 1 and len(h.accepted) == 1
        assert len(h.calls) == (2 if timeout else 1)
        assert all(at < h.accepted[0] for at, _ in h.renewals)
        assert (root / "starts").read_text().count("started") == 1
        print("LEASE", json.dumps(dict(interval_s=interval, held_s=h.accepted[0] - h.entered,
            renew_after_complete_s=[at - h.entered for at, _ in h.renewals if at > h.entered],
            posts=len(h.calls), unique_requests=len(set(h.calls)), accepted=len(h.accepted),
            observed_after_sync_s=clock()-end, renew_after_sync=0,
            late_stop_reply=h.late_reply.is_set())), flush=True)
    finally:
        h.release.set()
        h.retry.set()
        h.synced.set()
        worker.terminate()
        assert worker.wait(timeout=10) == 0
        h.shutdown()


for timeout in (False, True):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as scratch, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        exercise(Path(scratch), server, timeout)
