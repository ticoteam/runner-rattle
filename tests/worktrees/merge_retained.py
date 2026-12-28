"""Managed removal of an open merge. Local retention is distinct from WIP recovery."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from copy_retry import Fixture, WIP
from maintenance import Hub

CONFLICTS = ("file", "second")
TASK = "build"
BRANCH = "refs/heads/task/build"
OPEN = "Kept worktree with a Git operation in progress"


class Removal(Hub):
    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            return self.answer(dict(worktrees=[
                dict(link, id=name, owner="bot:pi", task_status="done")
                for name, link in self.server.links.items()]))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        rows = {row["link_id"]: row for row in body.get("worktrees", [])}
        if rows:
            hub.last = rows
        if rows.get("clean", {}).get("state") == "removed" and rows.get(TASK, {}).get("error"):
            self.answer(dict(turns_at_once=1))
            hub.done.set()
            return
        self.answer(dict(turns_at_once=1, worktree_actions=[
            dict(link_id=key, action="remove") for key in hub.links]))


def setup(f, peer):
    git, base = f.git, f.base
    for name in CONFLICTS:
        (base / name).write_text(f"base {name}\n")
    git(base, "add", *CONFLICTS)
    git(base, "commit", "-qm", "shared")
    git(peer.parent, "init", "-q", "--bare", "-b", "main", str(peer))
    git(base, "push", "-q", str(peer), "main")
    f.call("clean", "add")
    f.call(TASK, "add")
    tree, sibling = f.tree(TASK), peer.parent / "sibling"
    git(peer.parent, "clone", "-q", "--no-local", "--", str(peer), str(sibling))
    for folder, side, extra, content, ref in (
            (tree, "task", "other", "other\n", BRANCH),
            (sibling, "main", "mainonly", "main only\n", "refs/heads/main")):
        for name in CONFLICTS:
            (folder / name).write_text(f"{side} {name}\n")
        (folder / extra).write_text(content)
        git(folder, "add", *CONFLICTS, extra)
        git(folder, "commit", "-qm", side)
        git(folder, "push", "-q", str(peer), "HEAD:" + ref)
    git(base, "fetch", "-q", "--no-tags", str(peer), "refs/heads/main:refs/remotes/origin/main")
    assert not git(base, "remote")
    try:
        git(tree, "merge", "-q", "--no-edit", "origin/main")
    except subprocess.CalledProcessError as exc:
        assert exc.returncode == 1, exc
    else:
        raise AssertionError("merge unexpectedly succeeded")
    (tree / "other").write_bytes(b"edited\n")
    return tree


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as root, \
            tempfile.TemporaryDirectory(prefix="merge-peer-", dir="/tmp") as outside, \
            ThreadingHTTPServer(("127.0.0.1", 0), Removal) as hub:
        f, peer = Fixture(root, binary), Path(outside) / "peer.git"
        tree = setup(f, peer)
        git = f.git
        admin = Path(git(tree, "rev-parse", "--absolute-git-dir"))
        assert admin.is_relative_to(f.base / ".git/worktrees")
        tip = git(peer, "rev-parse", BRANCH)
        main = git(peer, "rev-parse", "main")
        assert git(tree, "rev-parse", "HEAD") == f.ref(BRANCH) == tip
        assert git(tree, "rev-parse", "MERGE_HEAD") == main
        for name in CONFLICTS:
            assert b"<<<<<<<" in (tree / name).read_bytes()
            for stage, side in enumerate(("base", "task", "main"), 1):
                assert git(tree, "show", f":{stage}:{name}") == f"{side} {name}"
        assert len(git(tree, "ls-files", "-u").splitlines()) == 6
        assert git(tree, "show", ":other") == "other" and git(tree, "show", ":mainonly") == "main only"
        assert (tree / "mainonly").read_bytes() == b"main only\n"

        def snapshot():
            registrations = git(f.base, "worktree", "list", "--porcelain").split("\n\n")
            own = [r for r in registrations if r.splitlines()[0] == f"worktree {tree}"]
            assert len(own) == 1 and f"branch {BRANCH}" in own[0]
            return (tree.stat().st_ino, admin.stat().st_ino, own,
                    git(tree, "ls-files", "--stage", "-z"), git(tree, "symbolic-ref", "HEAD"),
                    {name: (admin / name).read_bytes() for name in ("HEAD", "MERGE_HEAD", "gitdir")},
                    {p.name: (p.stat().st_mode, p.read_bytes()) for p in tree.iterdir()},
                    git(peer, "for-each-ref", "--format=%(refname) %(objectname)"))

        before = snapshot()
        hub.links = {name: f.link(name) for name in (TASK, "clean")}
        hub.done, hub.last = threading.Event(), {}
        f.config(url=f"http://127.0.0.1:{hub.server_port}", synthetic_worktree_links=hub.links,
                 closed_tasks={key: True for key in hub.links})
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(35), (proc.poll(), hub.last)
        finally:
            proc.terminate()
            assert proc.wait(timeout=12) == 0
            hub.shutdown()
        row = hub.last[TASK]
        assert row["state"] == "present" and row["error"] == OPEN and row["last_commit"] == tip, row
        assert "backed_up" not in row and f.ref(WIP + TASK) is None
        assert not f.tree("clean").exists()
        assert f.call(TASK, "inspect")["operation_in_progress"]
        assert snapshot() == before and f.ref(BRANCH) == tip
        assert (tree / "other").read_bytes() == b"edited\n"
        assert git(peer, "show", BRANCH + ":other") == "other"
        print("managed open merge retained in place with unrelated edit and both conflicts, no WIP")
