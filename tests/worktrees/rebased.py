"""Release a generated task only when its exact work has landed on main."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from maintenance import Hub


class Merged(Hub):
    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            return self.answer(dict(worktrees=[dict(id=k, task_id=k, owner="bot:pi", task_status="open",
                path=v["path"], branch=v["branch"], default_branch="main", prs_finished=k != "pending",
                detail=dict(release_requested=True)) for k, v in self.server.links.items()]))
        self.answer([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            hub = self.server
            rows = {row["link_id"]: row for row in data.get("worktrees", [])}
            if len(rows) == len(hub.links) and all(row.get("error") or row.get("state") == "removed"
                                                   for row in rows.values()):
                hub.results = rows
                hub.done.set()
                return self.answer(dict(turns_at_once=1))
            return self.answer(dict(turns_at_once=1, worktree_actions=[
                dict(action="remove", release=True, link_id=key) for key in hub.links]))
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          ThreadingHTTPServer(("127.0.0.1", 0), Merged) as hub):
        root = Path(tmp)
        projects = root / "projects"
        base = "repos/fixture"
        (projects / base).mkdir(parents=True)
        git(root, base, "init", "-q", "-b", "main")
        (projects / base / "base").write_text("original\n")
        git(root, base, "add", "--", "base")
        git(root, base, "commit", "-qm", "start")
        keys = ["reviewed", "extra", "pending", "whitespace", "stale", "unapproved"]
        links = hub.links = {k: dict(task_id=k, link_id=k, repo="pi", bot="pi", branch=f"task/{k}",
                                    path=f"tasks/merged/{k}", allow_release=True) for k in keys}
        cfg = dict(runner_id="merged", projects_dir="projects", repos=dict(pi="projects/" + base),
                   synthetic_worktree_links=links, url=f"http://127.0.0.1:{hub.server_port}", token="synthetic")
        settings = root / "runner.json"
        args = [sys.executable, supervisor, "--root", root, "--binary", binary]

        def worktree(task, op):
            settings.write_text(json.dumps(dict(cfg, task=task, bot="pi", worktrees=dict(pi=links[task]))))
            subprocess.run([*args, "worktree", op, "pi"], capture_output=True, timeout=10, check=True)

        heads = {}
        inodes = {}
        for key, spec in links.items():
            worktree(key, "add")
            path = spec["path"]
            inodes[key] = (projects / path).stat().st_ino
            report = projects / path / "report.md"
            report.write_text("alpha   beta\n" if key == "whitespace" else "alpha beta\n")
            git(root, path, "add", "--", "report.md")
            git(root, path, "commit", "-qm", "work " + key)
            if key == "extra":
                report.write_text("also local\n")
                git(root, path, "commit", "-qam", "still local")
            heads[key] = git(root, path, "rev-parse", "HEAD").strip()
        (projects / base / "parallel").write_text("elsewhere")
        git(root, base, "add", "--", "parallel")
        git(root, base, "commit", "-qm", "main moved")
        git(root, base, "cherry-pick", heads["reviewed"])
        main = git(root, base, "rev-parse", "HEAD").strip()
        assert git(root, base, "rev-list", "--count", heads["reviewed"], "--not", main).strip() == "1"
        for key, spec in links.items():
            if key != "unapproved":
                spec["reviewed_rebase"] = dict(task=heads[key], main=main if key != "stale" else "0" * 40)
        settings.write_text(json.dumps(cfg))
        hub.done, hub.results = threading.Event(), {}
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([*args, "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(18), (runner.poll(), hub.results)
        finally:
            runner.terminate()
            assert runner.wait(timeout=12) == 0
            hub.shutdown()
        for key, spec in links.items():
            path = projects / spec["path"]
            if key == "reviewed":
                assert hub.results[key]["state"] == "removed" and not path.exists(), hub.results[key]
                parked, = (path.parent / ".left-behind").glob("reviewed-*/checkout")
                assert parked.stat().st_ino == inodes[key]
                worktree(key, "restore")
            else:
                assert hub.results[key].get("error"), key
            assert path.stat().st_ino == inodes[key]
            assert git(root, spec["path"], "rev-parse", "HEAD").strip() == heads[key]
        assert (projects / links["extra"]["path"] / "report.md").read_text() == "also local\n"
        assert (projects / links["whitespace"]["path"] / "report.md").read_text() == "alpha   beta\n"
        assert git(root, base, "rev-parse", "HEAD").strip() == main
    print("reviewed equivalent task patch parked and restored, additional and disputed work retained")
