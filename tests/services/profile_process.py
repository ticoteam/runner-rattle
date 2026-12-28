"""Supervised browser lifetime with a synthetic page, leader and helper."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
SUPERVISOR = Path(__file__).resolve().parents[2] / "supervisor.py"
PAGE = dict(url="http://127.0.0.1:7190/page", elements=[dict(role="button")])

TOOL = r'''
import json, os, signal, subprocess, sys, time
from pathlib import Path

if sys.argv[1:2] != ["browser"]:
    sys.exit(2)
name = sys.argv[2]
assert "--user-data-dir=fixture-browsers/" + name + "/profile" in sys.argv[3:]
assert "--no-sandbox" not in sys.argv
signal.signal(signal.SIGTERM, signal.SIG_IGN)
helper = subprocess.Popen([sys.executable, "-c", """
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print("alive", flush=True)
time.sleep(60)
"""], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    start_new_session=name == "drop")
assert helper.stdout.readline() == b"alive\n"
with Path(name + ".jsonl").open("a") as log:
    print(json.dumps([os.getpid(), os.getpgrp(), helper.pid, os.getpgid(helper.pid)]), file=log)
if name == "early":
    sys.exit(7)
print("ready", flush=True)
for _ in range(3000):
    if name == "gone" and Path("leave").exists():
        sys.exit(0)
    time.sleep(.02)
'''


def trace(root, profile):
    return [json.loads(line) for line in (root / (profile + ".jsonl")).read_text().splitlines()]


def present(row):
    return [Path(f"/proc/{pid}").exists() for pid in (row[0], row[2])]


def command(name, profile, verb):
    return dict(id=name, profile=profile, verb=verb, args=dict(url=PAGE["url"]))


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.path.endswith("/runner-browser-commands?wait=25"):
            return self.reply([])
        with self.server.lock:
            batch, self.server.commands = self.server.commands, []
        self.reply(dict(commands=batch))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            self.server.opens.append(body["readiness"]["browser"]["open"])
        if self.path.endswith("/report"):
            name = self.path.split("/")[-2]
            with self.server.lock:
                if name == "closed":
                    self.server.at_close = present(trace(self.server.root, "first")[0])
                self.server.receipts.append((name, body))
        self.reply({})


def exercise(root, hub, binary):
    (root / "fake").mkdir()
    (root / "fake/tool.py").write_text(TOOL)
    (root / "projects").mkdir()
    settings = dict(url=f"http://127.0.0.1:{hub.server_port}", projects_dir="projects",
                    runner_id="pages", token="synthetic", synthetic_browser=True,
                    synthetic_browser_process=True, synthetic_integrations=dict(
                        pages=[PAGE], browser_launch=dict(platform="linux")))
    (root / "runner.json").write_text(json.dumps(settings))
    hub.lock, hub.root, hub.receipts, hub.at_close = threading.Lock(), root, [], None
    hub.opens = []
    hub.commands = [command(p, p, "open") for p in ("first", "gone", "early", "drop")]
    hub.commands += [command("read", "first", "read"), command("closed", "first", "close"),
                     command("fresh", "first", "open")]
    proc = subprocess.Popen([sys.executable, SUPERVISOR, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)

    def wait(check):
        end = time.monotonic() + 20
        while not check():
            assert time.monotonic() < end and proc.poll() is None, (proc.poll(), hub.receipts)
            time.sleep(.02)

    try:
        wait(lambda: len(hub.receipts) >= 7)
        answers = dict(hub.receipts)
        assert len(answers) == len(hub.receipts) == 7, hub.receipts
        assert all(answers[k]["ok"] for k in ("first", "gone", "drop", "read", "closed", "fresh")), answers
        assert answers["early"]["error"] == "session_lost"
        assert json.loads(answers["read"]["text"]) == [dict(role="button", ref="e1")]
        assert hub.at_close == [False, False], hub.at_close
        old, fresh = trace(root, "first")
        assert old[0] != fresh[0] and old[1] == old[3] and old[1] != os.getpgid(proc.pid)
        assert present(fresh) == [True, True]
        assert present(trace(root, "early")[0]) == [False, False]
        detached, = trace(root, "drop")
        assert detached[1] != detached[3] and present(detached) == [True, True]
        gone, = trace(root, "gone")
        assert present(gone) == [True, True]
        wait(lambda: hub.opens[-1:] == [3])
        previous = len(hub.opens)
        (root / "leave").touch()
        wait(lambda: 2 in hub.opens[previous:] and present(gone) == [False, False])
        with hub.lock:
            hub.commands = [command("after", "gone", "read")]
        wait(lambda: "after" in dict(hub.receipts))
        assert dict(hub.receipts)["after"]["error"] == "session_lost"
    finally:
        proc.terminate()
        proc.wait(timeout=15)
    assert proc.returncode == 0
    for profile in ("first", "gone", "early", "drop"):
        assert all(present(row) == [False, False] for row in trace(root, profile))
    print("browser fixture close, early exit, leader loss, relaunch and detached helper shutdown passed")


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory, \
        ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        exercise(Path(directory), server, Path(sys.argv[1]).resolve())
    finally:
        server.shutdown()
        thread.join(timeout=5)
