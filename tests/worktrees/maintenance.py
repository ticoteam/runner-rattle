"""Loopback maintenance actions and sealed disk fixture reporting."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time


LINK = dict(task_id="case", path="tasks/case/project", branch="task/case/local",
            bot="pi", repo="pi", setup_command="verify-index")


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, row):
        data = json.dumps(row).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            link = dict(LINK, id="approved", owner="bot:pi", updated="synthetic",
                        task_status="closed" if self.server.closing else "open")
            if self.server.closing:
                link["detail"] = dict(delete_requested=True, cleanup_retry_generation="next")
            return self.answer(dict(worktrees=[link, dict(link, id="unknown", path="tasks/case/other")]))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        hub.cleanup = body["readiness"].get("disk_cleanup", {})
        rows = body.get("worktrees", [])
        if rows:
            hub.reports.append(rows)
            if rows[0]["state"] == "present":
                hub.closing = True
            if rows[0]["state"] == "removed":
                hub.done.set()
                return self.answer(dict(turns_at_once=1))
        action = dict(action="prepare", link_id="approved")
        if hub.closing:
            action.update(action="remove", cleanup_retry_generation="next")
        self.answer(dict(turns_at_once=1, worktree_actions=[action, dict(action, link_id="unknown")]))


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        root = Path(temp)
        repo = root / "projects/repos/local"
        repo.mkdir(parents=True)
        for args in (["init", "-q", "-b", "main"], ["commit", "--allow-empty", "-qm", "fixture"]):
            subprocess.check_call(["/usr/bin/git", *args], cwd=repo,
                env=dict(PATH="/usr/bin:/bin", HOME=temp, GIT_CONFIG_GLOBAL="/dev/null",
                         GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                         GIT_AUTHOR_NAME="Synthetic", GIT_AUTHOR_EMAIL="synthetic@example.invalid",
                         GIT_COMMITTER_NAME="Synthetic", GIT_COMMITTER_EMAIL="synthetic@example.invalid"))
        disk = root / "disk-fixture"
        old = disk / "tmp/old/data"
        old.parent.mkdir(parents=True)
        (disk / ".synthetic").write_text("disposable-disk-fixture-v1")
        old.write_text("old")
        now = int(time.time())
        for path in (old, old.parent):
            os.utime(path, (now-86400, now-86400))
        volume = dict(op="apply", total_bytes=100*1024**3, free_bytes=1024**3, now=now,
                      held=[], mounts=[], keep=[], assigned=[], worktrees=[])
        (disk / "request.json").write_text(json.dumps(dict(volume, recheck=volume)))
        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
            hub.closing, hub.reports, hub.done = False, [], threading.Event()
            cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", runner_id="runner",
                       projects_dir="projects", repos=dict(pi="projects/repos/local"),
                       closed_tasks=dict(case=True), synthetic_disk=True,
                       synthetic_worktree_links=dict(approved=LINK))
            (root / "runner.json").write_text(json.dumps(cfg))
            threading.Thread(target=hub.serve_forever, daemon=True).start()
            proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                    stdout=subprocess.DEVNULL)
            try:
                assert hub.done.wait(18), (proc.poll(), hub.reports)
                assert all(len(rows) == 1 and rows[0]["link_id"] == "approved" for rows in hub.reports)
                assert any(rows[0]["state"] == "present" for rows in hub.reports)
                for rows in hub.reports:
                    row = rows[0]
                    assert row.keys() <= {"state", "link_id", "branch", "record_updated", "checkout_state",
                                          "dirty_files", "last_commit", "ahead", "error"}
                    if row["state"] == "present":
                        assert row["dirty_files"] == 0 and row["checkout_state"] == "ready"
                    if row["state"] == "removed":
                        assert "checkout_state" not in row
                assert not (root / "projects/tasks/case/project").exists()
                assert not (root / "projects/tasks/case/other").exists()
                assert hub.cleanup["freed_bytes"] == 3 and not old.exists()
            finally:
                proc.terminate()
                assert proc.wait(timeout=10) == 0
                hub.shutdown()
    print("runner worktree maintenance, generation-aware removal and disk heartbeat passed")
