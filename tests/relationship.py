"""One bot, two entity lanes, two live scratch paths and separate cleanup."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from http.server import ThreadingHTTPServer
from threading import Thread
from restart import Endpoint

assert __debug__
PI = r"""
import json, os, stat, sys, time
from pathlib import Path
home = Path(os.environ["HOME"])
cwd = Path.cwd()
aid = cwd.name
assert aid in ("first", "second")
assert cwd == home / "state-lanes/tmp/relationship-runs" / aid
assert cwd == Path(os.environ["HUB_WORKSPACE"]) == Path(os.environ["TICO_PROJECTS_DIR"])
assert stat.S_IMODE(cwd.stat().st_mode) == 0o700
assert stat.S_IMODE(cwd.parent.stat().st_mode) == 0o711
assert not list(cwd.iterdir())
assert "TICO_LEASE_FILE" not in os.environ
for line in sys.stdin:
    if json.loads(line)["type"] != "prompt":
        continue
    sid = sys.argv[sys.argv.index("--session-id") + 1]
    print(json.dumps(dict(type="session", id=sid)), flush=True)
    (cwd / "result").write_text(aid)
    (home / (aid + "-ready")).write_text(sid)
    deadline = time.monotonic() + 20
    while not (home / (aid + "-release")).exists():
        assert time.monotonic() < deadline
        time.sleep(.01)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content=aid))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
    break
"""


class Hub(Endpoint):
    def do_GET(self):
        self.answer([])

    def do_POST(self):
        h = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=4))
        if self.path.endswith("/jobs/claim"):
            h.busy.append(body.get("busy_lanes"))
            if h.queue:
                aid, lane = h.queue.pop(0)
                return self.answer(dict(attempt=dict(id=aid, lane="entity:" + lane, bot="relationship-worker",
                    config=dict(runtime="pi", session="bot"), message=dict(from_actor="human:fixture", body=aid),
                    thread_id="shared", synthetic_lease=True, lease_seconds=90)))
        if self.path.endswith("/started"):
            h.starts[self.path.split("/")[-2]] = body["thread_id"]
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            h.done[self.path.split("/")[-2]] = (body["outcome"], body.get("text"))
        self.answer({})


def check(root, hub):
    bot = "relationship-worker"
    cfg = dict(runner_id="lanes", url=f"http://127.0.0.1:{hub.server_port}", capacity=4, keep_warm=True,
               projects_dir="projects", repos={bot: "projects/shared"})
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    (root / "projects/shared").mkdir(parents=True)
    tree = root / "state-lanes/tmp/relationship-runs"
    hub.queue = [("first", "north"), ("second", "south")]
    hub.busy, hub.done, hub.starts = [], {}, {}
    Thread(target=hub.serve_forever, daemon=True).start()
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                             "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"],
                            stdout=subprocess.DEVNULL)

    def wait(fn):
        until = time.monotonic() + 12
        while not fn():
            assert proc.poll() is None and time.monotonic() < until, (hub.busy[-3:], hub.done, hub.starts)
            time.sleep(.02)

    try:
        wait(lambda: all((root / (aid + "-ready")).exists() for aid in ("first", "second")))
        assert not hub.done
        assert len(set(hub.starts.values())) == 2 and "shared" not in hub.starts.values()
        for aid in ("first", "second"):
            assert (root / (aid + "-ready")).read_text() == hub.starts[aid]
        wait(lambda: [bot + "|entity:north", bot + "|entity:south"] in hub.busy)
        for aid in ("first", "second"):
            assert (tree / aid / "result").read_text() == aid
            (root / (aid + "-release")).touch()
            wait(lambda: aid in hub.done and not (tree / aid).exists())
            assert hub.done[aid] == ("completed", aid)
        assert not list((root / "projects/shared").iterdir())
        assert not list(tree.iterdir())
    finally:
        proc.terminate()
        proc.wait(timeout=12)
        hub.shutdown()
    assert proc.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        check(Path(folder), server)
print("Concurrent relationship lanes, independent sessions, mode checks and ordered cleanup passed")
