"""Stop one supervised compute assignment without disturbing another."""
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
stop = threading.Event()
finished = threading.Event()
stamp = "2026-08-12T05:00:00Z"
stopped = "080c2a9f-6294-48a6-b258-517ae421ef1f"
kept = "3cbd643c-a25d-4639-8bec-397bfb2c99bf"
jobs = {stopped: "with-child", kept: "sibling"}
ends = {}


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
            self.wfile.flush()
            if stop.wait(15):
                self.wfile.write(b'id: 2\nevent: runner\ndata: {"kind":"capacity"}\n\n')
                self.wfile.flush()
            finished.wait(15)
        elif self.path.startswith("/api/v2/runners/compute/"):
            ident = self.path.rsplit("/", 1)[-1]
            self.reply(dict(id=ident, assigned_at=stamp, command=jobs[ident], memory_gb=1, hours=1))
        else:
            self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            self.reply(dict(compute_jobs=[
                dict(id=ident, assigned_at=stamp, stop=(ident == stopped and stop.is_set()))
                for ident in jobs if ident not in ends
            ]))
        elif self.path.startswith("/api/v2/runners/compute/"):
            ident = self.path.rsplit("/", 1)[-1]
            if data["state"] != "running":
                ends[ident] = data
            self.reply(dict(stop=False))
        else:
            self.reply({})


def wait(condition):
    end = time.monotonic() + 12
    while not condition():
        assert time.monotonic() < end, "supervised jobs did not reach the expected state"
        time.sleep(.02)


def held(stream):
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    fcntl.flock(stream, fcntl.LOCK_UN)
    return False


def exercise(root, port):
    settings = dict(runner_id="sim", projects_dir="bots", synthetic_events=True,
                    url=f"http://127.0.0.1:{port}")
    (root / "runner.json").write_text(json.dumps(settings))
    (root / "fake").mkdir()
    # File locks witness the lifetimes of these three fixtures.
    (root / "fake/job.py").write_text("""
import fcntl, subprocess, sys, time
from pathlib import Path
lock = open("leader.lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
if sys.argv[1] == "with-child":
    subprocess.Popen([sys.executable, "-I", "-c",
        "import fcntl,time; lock=open('child.lock','w'); fcntl.flock(lock,fcntl.LOCK_EX); "
        "open('child-ready','w').close(); time.sleep(40)"], start_new_session=True)
    while not Path("child-ready").exists():
        time.sleep(.01)
    Path("ready").touch()
    Path(".").chmod(0o500)
    time.sleep(40)
else:
    Path("ready").touch()
    for _ in range(1500):
        if Path("finish").exists():
            print("sibling finished")
            break
        time.sleep(.02)
""")
    a = root / "jobs" / stopped
    b = root / "jobs" / kept
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        wait(lambda: (a / "work/ready").is_file() and (b / "work/ready").is_file()
             and (a / "work").stat().st_mode & 0o777 == 0o500)
        with ((a / "work/leader.lock").open() as leader,
              (a / "work/child.lock").open() as detached,
              (b / "work/leader.lock").open() as sibling):
            assert held(leader) and held(detached) and held(sibling)
            stop.set()
            wait(lambda: stopped in ends and not a.exists())
            assert ends[stopped]["state"] == "stopped"
            assert not held(leader) and not held(detached) and held(sibling)
            assert kept not in ends
            (b / "work/finish").touch()
            wait(lambda: kept in ends and not b.exists())
            assert ends[kept]["state"] == "done" and not held(sibling)
            assert ends[kept]["log"] == "sibling finished"
    finally:
        child.terminate()
        child.wait(timeout=10)
        finished.set()
    assert child.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-children-", dir="/tmp") as directory:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            exercise(Path(directory), server.server_port)
        finally:
            server.shutdown()
            worker.join(timeout=5)
print("Stopped job and detached child exited, read-only checkout removed and sibling completed")
