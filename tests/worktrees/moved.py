"""Open tasks with a serialized destination on a disposable managed runner."""
from http.server import ThreadingHTTPServer
import json
import subprocess
import sys
import tempfile
import threading

from copy_retry import Fixture, WIP
from maintenance import Hub

# Check the conflicting ref before any background copy can hold the base lock.
CASES = ("clean", "same", "unapproved", "mismatch", "blocked", "closed", "open", "retained")
WARNING = "Worktree action failed, history kept"


def listed(link):
    name = link["task_id"]
    dest = "r1" if name == "same" else "r2"
    detail = {} if name in ("closed", "open") else dict(left_behind=dest)
    return dict(id=name, owner="bot:pi", repo="app", task_id=name, branch=link["branch"],
                path=link["path"], full_name="org/product", state="present",
                task_status="done" if name == "closed" else "open",
                detail_json=json.dumps(detail))


class Moved(Hub):
    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            self.server.lists += 1
            return self.answer(dict(worktrees=[listed(link) for link in self.server.links.values()]))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        rows = {r["link_id"]: r for r in body.get("worktrees", [])}
        if rows:
            hub.reports.append(rows)
        if (set(rows) == set(CASES) and rows["clean"].get("state") == "removed" and
                rows["retained"].get("backed_up") and rows["blocked"].get("backup_error")):
            self.answer(dict(turns_at_once=1))
            hub.done.set()
            return
        self.answer(dict(turns_at_once=1, worktree_actions=[dict(link_id=n, action="remove") for n in CASES]))


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Moved) as hub:
        f = Fixture(tmp, binary)
        (f.base / ".gitignore").write_text("notes.local.md\n")
        f.git(f.base, "add", ".gitignore")
        f.git(f.base, "commit", "-qm", "ignore local drafts")
        hub.links, hub.reports, hub.done, hub.lists = {}, [], threading.Event(), 0
        for name in CASES:
            f.call(name, "add")
            link = hub.links[name] = f.link(name)
            if name == "mismatch":
                link["detail_json"] = json.dumps(dict(left_behind="r3"))
            elif name == "retained":
                link["left_behind"] = "r2"  # legacy local approval
            elif name not in ("unapproved", "closed", "open"):
                link["detail_json"] = listed(link)["detail_json"]
        tips = {}
        for name in ("retained", "blocked"):
            (f.tree(name) / "one.txt").write_bytes(b"committed draft\n")
            f.git(f.tree(name), "add", "one.txt")
            tips[name] = f.commit(name, "private work")
            (f.tree(name) / "two.txt").write_bytes(b"loose draft\n")
        for name in ("retained", "blocked", "closed"):
            (f.tree(name) / "notes.local.md").write_bytes(b"ignored draft\x00")
        conflict = f.git(f.base, "commit-tree", "HEAD^{tree}", "-m", "other history")
        f.git(f.base, "update-ref", WIP + "blocked", conflict)
        f.config(url=f"http://127.0.0.1:{hub.server_port}", closed_tasks=dict(closed=True),
                 synthetic_worktree_links=hub.links)
        config = f.root / "runner.json"
        config.write_text(json.dumps(dict(json.loads(config.read_text()), runner_id="r1")))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, supervisor, "--root", tmp, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(35), (proc.poll(), hub.lists, hub.reports[-1:])
        finally:
            proc.terminate()
            assert proc.wait(timeout=12) == 0
            hub.shutdown()
        rows = hub.reports[-1]
        assert not f.tree("clean").exists()
        assert str(f.tree("clean")) not in f.git(f.base, "worktree", "list", "--porcelain")
        for name in CASES[1:]:
            assert rows[name]["state"] == "present" and (f.tree(name) / ".git").is_file()
            if name in ("same", "open"):
                assert "error" not in rows[name], rows[name]
            else:
                assert rows[name].get("error") == WARNING, rows[name]
        assert rows["retained"]["backed_up"] == f.ref(WIP + "retained") == tips["retained"]
        assert f.git(f.base, "show", WIP + "retained:one.txt") == "committed draft"
        assert f.git(f.base, "ls-tree", "--name-only", WIP + "retained", "--", "two.txt", "notes.local.md") == ""
        assert f.ref(WIP + "blocked") == conflict and "backed_up" not in rows["blocked"]
        assert rows["blocked"]["backup_error"].endswith("Saved copy holds other work, kept as it is")
        for name, tip in tips.items():
            assert f.git(f.tree(name), "rev-parse", "HEAD") == tip == f.ref("refs/heads/task/" + name)
            assert (f.tree(name) / "two.txt").read_bytes() == b"loose draft\n"
        for name in ("retained", "blocked", "closed"):
            assert (f.tree(name) / "notes.local.md").read_bytes() == b"ignored draft\x00"
        assert f.ref(WIP + "closed") is None
    print("moved open task, same machine, missing approval, WIP and ignored drafts passed", flush=True)
