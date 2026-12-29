"""Contended synthetic Claude starts with independent local load and plan gates."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread, Event
import time
from restart import Endpoint

assert __debug__
binary = Path(sys.argv[1]).resolve()
adapter = Path(__file__).resolve().parents[1] / "supervisor.py"
ids = ["owner", "queued", "plan"]


class Hub(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        who = self.path.split("/")[-2]
        if self.path.endswith("/heartbeat"):
            return self.answer(dict(turns_at_once=3, start_places=True))
        if self.path.endswith("/jobs/claim") and len(h.given) < (2 if h.early else 3):
            if h.given and "owner" not in h.starts:
                return self.answer({})
            who = ids[len(h.given)]
            h.given.append(who)
            job = dict(id=who, bot=who, lease_seconds=90, start_reserved=True,
                       start_reservation_seconds=180, message=dict(from_actor="human:fixture", body="id-" + who),
                       config=dict(runtime="claude", harness="claude"))
            if who == "plan":
                job["synthetic_subscription"] = dict(id="demo", runtime="claude", kind="claude_login",
                                                     revision=1, synthetic=True)
            return self.answer(dict(attempt=job))
        if self.path.endswith("/start-place"):
            h.places[who].append(body)
            if body.get("waiting") == "shared login":
                h.waiting.set()
            if body.get("waiting") == "computer busy: memory 98%":
                h.pressure.set()
            return self.answer(dict(reserved="waiting" not in body))
        if self.path.endswith("/started"):
            if h.early and who == "owner":
                (h.root / "state-cold/watch-owner.status").write_text("retain existing record")
            h.starts.append(who)
            h.before_spawn.append(bool(body.get("thread_id")) and "harness_allocated" not in body)
        if self.path.endswith("/events"):
            if who == "owner":
                h.errors.extend(e["payload"] for e in body["events"] if e["kind"] == "error")
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            h.done[who] = body["outcome"]
        return self.answer({})


def run(root, h, early):
    h.root, h.early, h.errors = root, early, []
    h.places = {key: [] for key in ids}
    h.given, h.starts, h.before_spawn, h.done = [], [], [], {}
    h.pressure, h.waiting = Event(), Event()
    Thread(target=h.serve_forever, daemon=True).start()
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(r'''
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["HOME"])
for line in sys.stdin:
    if json.loads(line)["type"] == "user":
        name, = [k for k in ("owner","plan","queued") if "id-" + k in line]
        (root/name).touch()
        if name == "owner":
            while not (root/"release").exists():
                time.sleep(.02)
        print(json.dumps(dict(type="result", result="ok", is_error=False)), flush=True)
        break
''')
    samples = [dict(at_ms=ms, meminfo=f"MemTotal: 1000 kB\nMemAvailable: {free} kB\n")
               for ms, free in [(0, 400), (3000, 20), (5000, 180), (6300, 210)]]
    cfg = dict(url=f"http://127.0.0.1:{h.server_port}", runner_id="cold", token="synthetic",
               projects_dir="projects", capacity=3, fixture_epoch_s=1700000000,
               runtimes=dict(claude=dict(synthetic_expiry_ms=1700000000000)),
               synthetic_afterwatch=early, synthetic_health=dict(samples=samples[:1] if early else samples))
    (root / "runner.json").write_text(json.dumps(cfg))
    proc = subprocess.Popen([sys.executable, adapter, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)
    try:
        if early:
            end = time.monotonic() + 10
            while len(h.done) < 2:
                assert proc.poll() is None and time.monotonic() < end, (h.starts, h.done, h.errors)
                time.sleep(.02)
            assert h.done == dict(owner="failed", queued="completed") and h.starts == ["owner", "queued"]
            assert not (root / "owner").exists() and (root / "queued").exists()
            assert (root / "state-cold/watch-owner.status").read_text() == "retain existing record"
            reason, = [e["error"] for e in h.errors if e.get("process_exit")]
            assert reason.startswith("tico-runner --reap: could not open status file ") and str(root) not in reason
            print("PASS status file collision before launch releases cold login hold and preserves existing file")
            return
        assert h.waiting.wait(6), (h.given, h.places, h.starts, h.done, (root / "owner").exists())
        assert h.pressure.wait(6)
        assert h.starts == ["owner", "plan"] and h.done == {"plan": "completed"}
        assert (root / "owner").exists() and not (root / "queued").exists()
        (root / "release").touch()
        deadline = time.monotonic() + 10
        while len(h.done) < 3:
            assert time.monotonic() < deadline and proc.poll() is None, (h.places, h.done)
            time.sleep(.05)
        assert h.done == {key:"completed" for key in ids} and h.starts == ["owner","plan","queued"]
        assert all(h.before_spawn) and h.places["owner"] == [{}] and h.places["plan"] == []
        requests = h.places["queued"]
        assert requests[:2] == [{}, dict(waiting="shared login")] and requests[-1] == {}
        assert dict(waiting="computer busy: memory 82%") in requests
        assert (root / "queued").exists()
    finally:
        (root / "release").touch()
        proc.terminate()
        proc.wait(timeout=10)
        h.shutdown()
    assert proc.returncode == 0
    print("Shared cold start released its place. Plan bypass, pressure and recovery passed")


for early in (False, True):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as path, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        run(Path(path), server, early)
