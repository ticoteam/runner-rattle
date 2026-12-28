"""Retry only acknowledged cleanup requests in disposable generated Git checkouts."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import Endpoint


class Cleanup(Endpoint):
    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            hub = self.server
            assert hub.sent.wait(5)
            rows = []
            for name, spec in hub.links.items():
                detail = dict(cleanup_requested=name != "not-asked", cleanup_gave_up=name == "gave-up")
                status = {"declined": "declined", "open": "doing"}.get(name, "done")
                row = dict(spec, id=name, owner="bot:pi", task_status=status,
                           state="removed" if name == "gone" else "present")
                if name == "done":
                    row["detail"] = detail
                else:
                    row["detail_json"] = json.dumps(detail)
                rows.append(row)
            return self.answer(dict(worktrees=rows))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        hub.beats.append(body)
        queued = [] if hub.sent.is_set() else [dict(action="prepare", link_id="queued")]
        self.answer(dict(turns_at_once=1, worktree_actions=queued))
        hub.sent.set()
        rows = body.get("worktrees", [])
        if any(row["state"] == "removed" for row in rows):
            hub.done.set()


def exercise(binary, schema, heartbeat):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp,
          ThreadingHTTPServer(("127.0.0.1", 0), Cleanup) as hub):
        root = Path(temp)
        repo = root / "projects/repos/local"
        repo.mkdir(parents=True)
        git(root, "repos/local", "init", "-q", "-b", "main")
        (repo / "tracked").write_text("seed\n")
        git(root, "repos/local", "add", "--", "tracked")
        git(root, "repos/local", "commit", "-qm", "seed")
        keys = ["done", "declined", "open", "gave-up", "gone", "not-asked", "queued", "changed",
                "unpublished", "reopened"]
        links = {key: dict(bot="pi", repo="pi", task_id=key, path=f"tasks/{key}/local",
                           branch=f"task/{key}/local") for key in keys}
        cfg = dict(runner_id="urgent", projects_dir="projects", repos=dict(pi="projects/repos/local"))
        settings = root / "runner.json"
        command = [sys.executable, "supervisor.py", "--root", root, "--binary", binary]
        for name, spec in links.items():
            local = dict(cfg, task=name, bot="pi", worktrees=dict(pi=dict(spec, link_id=name)))
            settings.write_text(json.dumps(local))
            subprocess.run([*command, "worktree", "add", "pi"], check=True, stdout=subprocess.DEVNULL, timeout=12)
        tasks = root / "projects/tasks"
        (tasks / "changed/local/tracked").write_text("edit\n")
        git(root, "tasks/unpublished/local", "commit", "--allow-empty", "-qm", "history")
        tip = git(root, "tasks/unpublished/local", "rev-parse", "HEAD")
        disk = root / "disk-fixture"
        disk.mkdir()
        (disk / ".synthetic").write_text("disposable-disk-fixture-v1")
        request = dict(op="apply", total_bytes=100*1024**3, free_bytes=1024**3, now=int(time.time()),
                       mounts=[], held=[], keep=[], assigned=[], worktrees=[])
        (disk / "request.json").write_text(json.dumps(dict(request, recheck=request)))
        cfg.update(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", synthetic_disk=True,
                   synthetic_worktree_links=links, synthetic_urgent_cleanup=True,
                   closed_tasks={name: name != "reopened" for name in keys})
        settings.write_text(json.dumps(cfg))
        hub.links, hub.sent, hub.done, hub.beats = links, threading.Event(), threading.Event(), []
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([*command, "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(25), (proc.poll(), len(hub.beats))
        finally:
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
        for beat in hub.beats:
            schema.check(heartbeat, beat)
        rows = {r["link_id"]: r for r in hub.beats[-1]["worktrees"]}
        assert rows.keys() == links.keys()
        for name, row in rows.items():
            removed = name in ("done", "declined")
            assert row["state"] == ("removed" if removed else "present"), (name, row["state"])
            assert (tasks / name / "local").is_dir() != removed
            assert bool(row.get("error")) == (name in ("changed", "unpublished"))
        assert (tasks / "changed/local/tracked").read_text() == "edit\n"
        assert git(root, "tasks/unpublished/local", "rev-parse", "HEAD") == tip
    print("pressure retry removed only approved done and declined links, kept queued, disputed and unsaved work")
