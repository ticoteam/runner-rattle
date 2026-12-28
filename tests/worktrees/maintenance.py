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
            hub = self.server
            link = dict(LINK, id="approved", owner="bot:pi", updated="synthetic",
                        task_status="closed" if hub.commit and not hub.restore else "open")
            hub.trace.append(("list", link["task_status"], hub.closing, hub.restore))
            if hub.closing and not hub.restore:
                link["detail"] = dict(delete_requested=True, cleanup_retry_generation="next")
            elif hub.commit and not hub.restore:
                link["prs_finished"] = False
            return self.answer(dict(worktrees=[link, dict(link, id="unknown", path="tasks/case/other")]))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        hub.cleanup = body["readiness"].get("disk_cleanup", {})
        rows = body.get("worktrees", [])
        checkout = hub.repo.parents[1] / LINK["path"]
        if rows:
            hub.reports.append(rows)
            if rows[0]["state"] == "present":
                if not hub.commit:
                    # Close the task while its open review is missing a commit.
                    # This local branch stands in for the remote review tip.
                    hub.review = hub.git(checkout, "rev-parse", "HEAD")
                    hub.git(checkout, "branch", "review", hub.review)
                    hub.git(checkout, "commit", "--allow-empty", "-qm", "synthetic progress")
                    hub.commit = hub.git(checkout, "rev-parse", "HEAD")
                elif rows[0].get("backed_up") == hub.commit and not hub.probe:
                    assert rows[0].get("error") == "Worktree action failed, history kept"
                    assert hub.git(hub.repo, "rev-parse", "refs/rattle/wip/case") == hub.commit
                    assert hub.git(hub.repo, "rev-parse", "refs/heads/review") == hub.review
                    (checkout / ".git").rename(checkout / ".held-pointer")
                    hub.probe = True
            if hub.restore and rows[0].get("error") == "Restore refused because the path is occupied by another folder":
                assert (checkout / "note").read_text() == "preserved"
                hub.done.set()
                return self.answer(dict(turns_at_once=1))
            if hub.probe and not hub.closing and rows[0].get("error") == "Tracked path is not a Git worktree":
                (checkout / ".held-pointer").rename(checkout / ".git")
                # Simulate landing the history. Explicit cleanup should now
                # retry immediately despite the failed action's backoff.
                hub.git(hub.repo, "merge", "--ff-only", "--no-edit", hub.commit)
                hub.closing = True
            if rows[0]["state"] == "removed" and not hub.restore:
                assert not checkout.exists()
                checkout.mkdir(parents=True)
                (checkout / "note").write_text("preserved")
                hub.restore = True
        action = dict(action="prepare", link_id="approved")
        if hub.restore:
            action.update(action="restore")
        elif hub.closing:
            action.update(action="remove", cleanup_retry_generation="next")
        elif hub.commit:
            action.update(action="remove")
        hub.trace.append(("action", action["action"], rows[0]["state"] if rows else "empty"))
        self.answer(dict(turns_at_once=1, worktree_actions=[action, dict(action, link_id="unknown")]))


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        root = Path(temp)
        repo = root / "projects/repos/local"
        repo.mkdir(parents=True)
        def git(cwd, *args):
            return subprocess.check_output(["/usr/bin/git", *args], cwd=cwd, text=True, timeout=5,
                env=dict(PATH="/usr/bin:/bin", HOME=temp, GIT_CONFIG_GLOBAL="/dev/null",
                         GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                         GIT_AUTHOR_NAME="Synthetic", GIT_AUTHOR_EMAIL="synthetic@example.invalid",
                         GIT_COMMITTER_NAME="Synthetic", GIT_COMMITTER_EMAIL="synthetic@example.invalid")).strip()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "commit", "--allow-empty", "-qm", "fixture")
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
            hub.trace = []
            hub.probe, hub.restore = False, False
            hub.repo, hub.git, hub.commit = repo, git, ""
            cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", runner_id="runner",
                       projects_dir="projects", repos=dict(pi="projects/repos/local"),
                       closed_tasks=dict(case=True), synthetic_disk=True, synthetic_backup=True,
                       synthetic_worktree_links=dict(approved=LINK))
            (root / "runner.json").write_text(json.dumps(cfg))
            threading.Thread(target=hub.serve_forever, daemon=True).start()
            proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                    stdout=subprocess.DEVNULL)
            try:
                assert hub.done.wait(18), (proc.poll(), hub.trace[-24:], hub.reports[-4:])
                restored = hub.trace.index(("action", "restore", "removed"))
                assert ("list", "open", True, True) in hub.trace[restored + 1:]
                assert all(len(rows) == 1 and rows[0]["link_id"] == "approved" for rows in hub.reports)
                assert any(rows[0]["state"] == "present" for rows in hub.reports)
                assert hub.commit and any(rows[0].get("backed_up") == hub.commit and rows[0]["ahead"] == 1
                                          for rows in hub.reports if rows[0]["state"] == "present")
                for rows in hub.reports:
                    row = rows[0]
                    assert row.keys() <= {"state", "link_id", "branch", "record_updated", "checkout_state",
                                          "dirty_files", "last_commit", "ahead", "error", "backup_error", "backed_up"}
                    if row["state"] == "present":
                        assert row["dirty_files"] == 0 and row["checkout_state"] == "ready"
                    if row["state"] == "removed":
                        assert "checkout_state" not in row
                assert (root / "projects/tasks/case/project/note").read_text() == "preserved"
                assert not (root / "projects/tasks/case/other").exists()
                assert hub.cleanup["freed_bytes"] == 3 and not old.exists()
            finally:
                proc.terminate()
                assert proc.wait(timeout=10) == 0
                hub.shutdown()
        import kept
        kept.exercise(root, binary, supervisor, git)
        import recovery
        recovery.exercise(root, binary, supervisor, git)
        import turns
        turns.exercise(root, binary, supervisor)
    print("local backup, error precedence, generation-aware removal and disk heartbeat passed")
