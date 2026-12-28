"""Exercise synthetic volume snapshots through the normal loopback runner."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from contract import Schema
from restart import Endpoint

assert __debug__
BINARY = str(Path(sys.argv[1]).resolve())
ROOT = Path(sys.argv[2]) / "contracts/runner"
REQUEST = Schema(ROOT / "requests.json")
HEARTBEAT = json.loads((ROOT / "wire.json").read_text())["endpoints"]["heartbeat"]["request"]
GB = 1024**3


class Hub(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            self.server.beats.append(body)
            self.answer(dict(turns_at_once=1))
            if "disk_cleanup" in body["readiness"]:
                self.server.ready.set()
        else:
            self.answer({})


def run(root, request, config, handler=Hub):
    disk = root / "disk-fixture"
    disk.mkdir(exist_ok=True)
    (disk / ".synthetic").write_text("disposable-disk-fixture-v1")
    (disk / "request.json").write_text(json.dumps(dict(request, recheck=request)))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as hub:
        hub.beats, hub.ready = [], threading.Event()
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", runner_id="runner",
                   projects_dir="projects", synthetic_disk=True, **config)
        (root / "runner.json").write_text(json.dumps(cfg))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, "supervisor.py", "--root", root,
                                 "--binary", BINARY, "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.ready.wait(15), (proc.poll(), len(hub.beats))
        finally:
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
        for beat in hub.beats:
            REQUEST.check(HEARTBEAT, beat)
        return hub.beats[-1]["readiness"]["disk_cleanup"]


def sample(name, device):
    return dict(name=name, device=device, free_before_bytes=GB, free_after_bytes=GB + device)


def exercise():
    volume = dict(op="apply", total_bytes=100*GB, free_bytes=GB, now=int(time.time()),
                  held=[], mounts=[], keep=[], assigned=[], worktrees=[])
    workspace = dict(sample("workspace", 1), free_after_bytes=20*GB)
    temp = sample("tmp", 4)
    home = sample("home", 2)
    docker = sample("docker", 5)
    for rows, expected, compact in [
        ([docker, temp, sample("tmp", 5), home, workspace], [workspace, home, temp, docker], False),
        ([workspace, sample("home", 1), sample("tmp", 1), temp, sample("docker", 4)], [workspace, temp], False),
        ([workspace, dict(home, free_after_bytes=None), sample("tmp", 2), dict(temp, device=-2),
          dict(temp, free_before_bytes="500"), sample("unknown", 6), docker], [workspace, docker], False),
        ([workspace, home, temp, docker], [], True),
        ([workspace] * 65, [], False),
    ]:
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
            report = run(Path(directory), dict(volume, volume_samples=rows), dict(compact_disk=compact))
            assert report["free_before_bytes"] == GB and report["freed_bytes"] == 0
            assert report["free_after_bytes"] == (20*GB if len(rows) <= 64 else GB)
            assert report["still_low"] == (len(rows) > 64)
            if expected:
                assert report["volumes"] == [{k: v for k, v in row.items() if k != "device"} for row in expected]
            else:
                assert "volumes" not in report
    print("disk heartbeat contract, shared devices, missing observations and compact projection passed")


if __name__ == "__main__":
    exercise()
