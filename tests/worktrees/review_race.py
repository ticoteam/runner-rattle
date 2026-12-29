"""A main-lane turn supersedes an outstanding low-space session review."""
import datetime
import fcntl
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import Endpoint, PI


class Observed(ThreadingHTTPServer):
    daemon_threads = False

    def handle_error(self, request, client_address):
        self.errors.append(sys.exc_info()[0].__name__)


class Racing(Endpoint):
    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            return self.answer([dict(bot="qa", config=dict(runtime="pi"))])
        self.answer([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/runners/me/session-tasks"):
            hub.reviewed += 1
            first = hub.reviewed == 1
            if first:
                hub.discovery.set()
                if not hub.provider.wait(10):
                    return self.answer({})
            else:
                hub.after = hub.completed and (hub.root / "append").exists()
            rows = []
            for item in data["sessions"]:
                age = 10 if not first and item["task"] == "raced" else 200000
                at = datetime.datetime.fromtimestamp(hub.now - age, datetime.timezone.utc).isoformat()
                rows.append(dict(item, owner="bot:qa", status="open", last_turn_at=at))
            try:
                return self.answer(dict(sessions=rows))
            except (BrokenPipeError, ConnectionResetError):
                # The scheduler may already have discarded the stale call.
                if not first:
                    raise
                hub.cancelled.append("stale")
                return
            finally:
                if first:
                    hub.sent.set()
        if self.path.endswith("/jobs/claim") and hub.discovery.is_set() and not hub.claimed.is_set():
            hub.claimed.set()
            if not hub.gate_free.wait(8):
                return self.answer({})
            return self.answer(dict(attempt=dict(id="race", bot="qa", task=dict(id="raced"),
                lane="main", config=dict(runtime="pi"), prompt="synthetic", lease_seconds=90)))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.completed = data["outcome"] == "completed"
        try:
            self.answer({})
        except (BrokenPipeError, ConnectionResetError):
            if not (hub.stopping.is_set() and self.path.endswith("/jobs/claim")):
                raise
            hub.cancelled.append("shutdown")


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          Observed(("127.0.0.1", 0), Racing) as hub):
        root = hub.root = Path(tmp)
        hub.now = int(time.time())
        base = root / "projects/bot-qa"
        base.mkdir(parents=True)
        git(root, base.name, "init", "-q", "-b", "main")
        (base / "tracked").write_text("keep")
        git(root, base.name, "add", "--", "tracked")
        git(root, base.name, "commit", "-qm", "seed")
        head = git(root, base.name, "rev-parse", "HEAD").strip()
        approved = {"qa/raced": head, "qa/idle": head}
        cfg = dict(runner_id="race", token="synthetic", projects_dir="projects", repos=dict(qa="projects/bot-qa"),
                   synthetic_session_checkouts=True, closed_tasks=dict(raced=False, idle=False),
                   url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_session_review=dict(apply=True, low_disk=True, held=[], now_s=hub.now, open_heads=approved))
        settings = root / "runner.json"
        cli = [sys.executable, supervisor, "--root", root, "--binary", binary]
        tasks = root / "projects/sessions/bot-qa"
        for key in ("raced", "idle"):
            spec = dict(link_id=f"session-qa-{key}", branch=f"rattle-session/qa/{key}", path=f"sessions/bot-qa/{key}")
            settings.write_text(json.dumps(dict(cfg, bot="qa", task=key, worktrees=dict(qa=spec))))
            subprocess.run([*cli, "worktree", "add", "qa"], check=True, capture_output=True, timeout=10)
            folder = tasks / key
            admin = Path((folder / ".git").read_text().strip().removeprefix("gitdir: "))
            for item in (folder, admin / "index", admin / "logs/HEAD"):
                os.utime(item, (1000, 1000))
        owner = (tasks / "raced").stat().st_ino
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI.replace("for line in sys.stdin:",
            'assert pathlib.Path.cwd() == home / "projects/bot-qa"\nfor line in sys.stdin:'))
        settings.write_text(json.dumps(cfg))
        report = root / "state-race/session-review.json"
        hub.reviewed, hub.completed, hub.after = 0, False, False
        hub.errors, hub.cancelled, hub.stopping = [], [], threading.Event()
        hub.discovery, hub.provider, hub.sent = [threading.Event() for _ in range(3)]
        hub.claimed, hub.gate_free = threading.Event(), threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        with (base / ".git/tico-lock-recovery").open("ab") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            runner = subprocess.Popen([*cli, "run"], stdout=subprocess.DEVNULL)
            try:
                assert hub.claimed.wait(8), (runner.poll(), hub.reviewed)
                assert hub.discovery.is_set() and not report.exists()
                fcntl.flock(file, fcntl.LOCK_UN)
                hub.gate_free.set()
                deadline = time.monotonic() + 8
                while not (root / "starts").exists():
                    assert runner.poll() is None and time.monotonic() < deadline, hub.completed
                    time.sleep(.01)
                hub.provider.set()
                assert hub.sent.wait(5)
                time.sleep(.15)
                assert not report.exists() and hub.reviewed == 1 and not hub.completed
                assert all((tasks / key / "tracked").is_file() for key in ("raced", "idle"))
                (root / "append").touch()
                deadline = time.monotonic() + 12
                while not report.is_file():
                    assert runner.poll() is None and time.monotonic() < deadline, (hub.reviewed, hub.completed)
                    time.sleep(.02)
                result = json.loads(report.read_text())
                assert hub.reviewed == 2 and hub.after and result["removed"] == ["qa/idle"], result
                assert (tasks / "raced").stat().st_ino == owner and (tasks / "raced/tracked").read_text() == "keep"
                assert not (tasks / "idle").exists()
            finally:
                hub.gate_free.set()
                hub.provider.set()
                (root / "append").touch()
                hub.stopping.set()
                runner.terminate()
                assert runner.wait(timeout=12) == 0
                hub.shutdown()
    assert not hub.errors, hub.errors
    assert hub.cancelled.count("stale") <= 1 and hub.cancelled.count("shutdown") <= 1
    print("main-lane claim during review invalidates stale session answer, recent task retained")
