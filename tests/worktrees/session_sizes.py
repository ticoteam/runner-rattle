"""Loopback session-worktree measurements on generated directories only."""
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import stat
import subprocess
import sys
import tempfile
import threading
import time


class Heartbeats(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            doc = request.get("readiness", {}).get("session_worktrees")
            if doc is not None:
                self.server.reports.put((time.monotonic(), doc))
            return self.answer(dict(turns_at_once=1))
        self.answer({})


def expected(folder):
    # Immediate real directories only, including the directory inode itself.
    roots = [tree for tree in folder.iterdir() if stat.S_ISDIR(tree.lstat().st_mode)]
    allocated = {}
    for tree in roots:
        for item in (tree, *tree.rglob("*")):
            info = item.lstat()
            allocated[info.st_dev, info.st_ino] = info.st_blocks * 512
    return dict(count=len(roots), bytes=sum(allocated.values()))


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Heartbeats) as hub:
        root = Path(temp)
        projects = root / "projects"
        projects.mkdir()
        sessions = projects / "sessions"
        stage = projects / "stage"
        qa = stage / "bot-qa"
        for name in ("first", "second", "third"):
            (qa / name).mkdir(parents=True)
            (qa / name / ".git").write_text("fixture")
        large = qa / "first/video.bin"
        large.write_bytes(b"x"*2**21)
        for link in ("first/alias", "second/alias"):
            os.link(large, qa / link)
        (qa / "stray").touch()
        elsewhere = root / "other"
        elsewhere.mkdir()
        (elsewhere / "omit").write_bytes(b"x"*2**20)
        (qa / "linked").symlink_to(elsewhere)
        (qa / "third/linked").symlink_to(elsewhere)
        (stage / "bot-link").symlink_to(elsewhere)
        (stage / "bot-empty").mkdir()
        for name in ("not-bot", "bot-.hidden", "bot-"+"a"*101, "bot-bad name"):
            (stage / name / "first").mkdir(parents=True)
        (stage / "bot-dev/task/src").mkdir(parents=True)
        (stage / "bot-dev/task/src/main").write_text("fixture")
        os.link(large, stage / "bot-dev/task/also-owned")
        # The file's apparent length must not count as allocated storage.
        with (stage / "bot-dev/task/sparse").open("wb") as output:
            output.truncate(10*2**20)
        whole = {bot: expected(stage / ("bot-"+bot)) for bot in ("qa", "dev")}
        assert whole["qa"]["count"] == 3 and whole["dev"]["count"] == 1
        hub.reports = queue.Queue()
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", runner_id="test",
                   projects_dir="projects", synthetic_session_sizes=True, synthetic_session_interval_ms=750)
        (root / "runner.json").write_text(json.dumps(cfg))
        proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        def next_report(ready):
            deadline = time.monotonic()+8
            while True:
                assert proc.poll() is None
                at, doc = hub.reports.get(timeout=max(.05, deadline-time.monotonic()))
                assert set(doc) == {"at", "bots"} and datetime.fromisoformat(doc["at"]).tzinfo is not None
                if ready(at, doc):
                    return doc
                assert time.monotonic() < deadline

        blocked = sessions / "bot-dev/task/src"
        try:
            assert next_report(lambda at, doc: True)["bots"] == {}
            stage.rename(sessions)
            complete = next_report(lambda at, doc: bool(doc["bots"]))
            assert complete["bots"] == whole
            blocked.chmod(0)
            for i in range(205):
                (sessions / f"bot-small{i:03}" / "tree").mkdir(parents=True)
            # A partial pass must retain both the previous totals and time.
            later = time.monotonic()+1
            assert next_report(lambda at, doc: at >= later) == complete
            blocked.chmod(0o700)
            limited = next_report(lambda at, doc: len(doc["bots"]) == 200)
            assert set(limited["bots"]) == {"qa", "dev"} | {f"small{i:03}" for i in range(198)}
            assert limited["bots"]["qa"] == whole["qa"]
        finally:
            if blocked.exists():
                blocked.chmod(0o700)
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
    print("session worktree readiness, allocated blocks and scan retention passed", flush=True)
