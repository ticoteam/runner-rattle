"""Two active leases share one local slot. Only an atomic positive reply admits."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from restart import Endpoint, PI

assert __debug__


class Places(Endpoint):
    def do_POST(self):
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if action == "heartbeat":
            return self.answer(dict(turns_at_once=1, start_places=True))
        if action == "claim" and len(hub.sent) < 2:
            key = ("waiting", "admitted")[len(hub.sent)]
            hub.sent.append(key)
            return self.answer(dict(attempt=dict(
                id=key, bot=key, start_reservation_seconds=180, lease_seconds=90,
                message=dict(body=key, from_actor="human:fixture"), config=dict(runtime="pi"))))
        if action == "start-place":
            if aid == "admitted":
                return self.answer(dict(reserved=True))
            hub.asks.append(body)
            replies = [dict(reserved=False), dict(reserved=False, waiting="computer busy"),
                       dict(reserved=True), dict(reserved=False), dict(reserved=False, stop=True)]
            return self.answer(replies[len(hub.asks)-1])
        if action == "started":
            hub.starts.append((aid, len(hub.asks)))
        if action == "renew" and aid == "waiting" and hub.starts and "admitted" not in hub.done:
            hub.renewed.set()
        if action == "events":
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if action == "complete":
            hub.done[aid] = body["outcome"]
            self.answer({})
            if len(hub.done) == 2:
                hub.finished.set()
            return
        self.answer({})


with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
        ThreadingHTTPServer(("127.0.0.1", 0), Places) as hub:
    root = Path(tmp)
    hub.starts, hub.asks, hub.sent, hub.done = [], [], [], {}
    hub.renewed, hub.finished = Event(), Event()
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    (root / "runner.json").write_text(json.dumps(dict(
        runner_id="atomic", capacity=1, synthetic_renew_ms=250, projects_dir="projects",
        token="synthetic", url=f"http://127.0.0.1:{hub.server_port}")))
    Thread(target=hub.serve_forever, daemon=True).start()
    runner = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                               "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"],
                              stdout=subprocess.DEVNULL)
    try:
        assert hub.renewed.wait(7), (runner.poll(), hub.sent, hub.asks, hub.starts)
        db = root / "state-atomic/runner.sqlite"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            assert dict(conn.execute("SELECT id, phase FROM attempts")) == dict(waiting="claimed", admitted="running")
        (root / "append").touch()
        assert hub.finished.wait(12), (runner.poll(), hub.asks, hub.starts, hub.done)
    finally:
        (root / "append").touch(exist_ok=True)
        runner.terminate()
        assert runner.wait(timeout=10) == 0
        hub.shutdown()
    assert hub.asks == [{}] * 5, hub.asks
    assert hub.starts == [("admitted", 1)], hub.starts
    assert hub.done == dict(waiting="interrupted", admitted="completed")
    assert (root / "starts").read_text().splitlines() == ["started"]
    print("PASS five place replies, two leases, one local slot, one start and stop before allocation")
