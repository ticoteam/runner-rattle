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
COPIED = "Kept open merge and copied one unrelated edit to local WIP"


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


def setup(f, peer, conflicts, edit):
    git, base = f.git, f.base
    for name in conflicts:
        (base / name).write_text(f"base {name}\n")
    git(base, "add", *conflicts)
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
        for name in conflicts:
            (folder / name).write_text(f"{side} {name}\n")
        (folder / extra).write_text(content)
        git(folder, "add", *conflicts, extra)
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
    (tree / "other").write_bytes(edit)
    return tree


def recover(f, peer, tip, conflicts, edit):
    ref = WIP + TASK
    saved = f.ref(ref)
    assert saved and f.git(f.base, "rev-list", "--parents", "-1", saved) == f"{saved} {tip}"
    # Only the test transports objects. A fresh runner has no original
    # registration, remote task ref, merge entries or working files.
    f.git(f.base, "push", "-q", str(peer), f"{ref}:{ref}")
    assert f.git(peer, "rev-parse", BRANCH) == tip

    class Rescue(Fixture):
        def link(self, task):
            link = super().link(task)
            return dict(link, recovery=dict(branch=link["branch"], published_head=tip))

    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as fresh:
        new = Rescue(fresh, f.binary)
        new.git(new.base, "fetch", "-q", "--no-tags", "--no-write-fetch-head", str(peer), f"{ref}:{ref}")
        assert new.ref(BRANCH) is None and new.ref(ref) == saved
        row = new.call(TASK, "restore", synthetic_worktree_links={TASK: new.link(TASK)})
        assert row["head"] == row["backup_head"] == saved
        tree = new.tree(TASK)
        assert new.git(tree, "status", "--porcelain") == ""
        expected = {name: f"task {name}\n".encode() for name in conflicts}
        expected["other"] = edit
        assert {p.name: p.read_bytes() for p in tree.iterdir() if p.name != ".git"} == expected


def case(binary, supervisor, mode):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as root, \
            tempfile.TemporaryDirectory(prefix="merge-peer-", dir="/tmp") as outside, \
            ThreadingHTTPServer(("127.0.0.1", 0), Removal) as hub:
        f, peer = Fixture(root, binary), Path(outside) / "peer.git"
        conflicts = ("file",) if mode == "bytes" else CONFLICTS
        edit = b"edited \xff\n" if mode == "bytes" else b"edited\n"
        tree = setup(f, peer, conflicts, edit)
        git = f.git
        admin = Path(git(tree, "rev-parse", "--absolute-git-dir"))
        assert admin.is_relative_to(f.base / ".git/worktrees")
        tip = git(peer, "rev-parse", BRANCH)
        main = git(peer, "rev-parse", "main")
        assert git(tree, "rev-parse", "HEAD") == f.ref(BRANCH) == tip
        assert git(tree, "rev-parse", "MERGE_HEAD") == main
        for name in conflicts:
            assert b"<<<<<<<" in (tree / name).read_bytes()
            for stage, side in enumerate(("base", "task", "main"), 1):
                assert git(tree, "show", f":{stage}:{name}") == f"{side} {name}"
        assert len(git(tree, "ls-files", "-u").splitlines()) == 3 * len(conflicts)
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

        if mode in ("manual", "staged"):
            (tree / "file").write_bytes(b"manual resolution\n")
            if mode == "staged":
                git(tree, "add", "file")
        if mode == "ignored":
            (f.base / ".git/info/exclude").write_text("draft.local\n")
            (tree / "draft.local").write_bytes(b"ignored draft\n")
        if mode == "occupied":
            git(f.base, "update-ref", WIP + TASK, main)
        if mode in ("unsupported", "fatal"):
            supervisor = str(Path(__file__).resolve())
            if mode == "fatal":
                (f.root / "force-code").write_text("128")
        before = snapshot()
        hub.links = {name: f.link(name) for name in (TASK, "clean")}
        if mode != "retained":
            draft_head = main if mode == "stale-head" else tip
            hub.links[TASK]["merge_draft"] = dict(file="other", head=draft_head, incoming=main)
        hub.done, hub.last = threading.Event(), {}
        f.config(url=f"http://127.0.0.1:{hub.server_port}", synthetic_worktree_links=hub.links,
                 closed_tasks={key: True for key in hub.links})
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(35), (mode, proc.poll(), hub.last)
        finally:
            proc.terminate()
            assert proc.wait(timeout=12) == 0
            hub.shutdown()
        row = hub.last[TASK]
        copied = mode in ("text", "bytes")
        assert row["state"] == "present" and row["last_commit"] == tip, row
        assert row["error"] == (COPIED if copied else OPEN), (mode, row)
        assert "backed_up" not in row
        assert not f.tree("clean").exists()
        assert f.call(TASK, "inspect")["operation_in_progress"]
        assert snapshot() == before and f.ref(BRANCH) == tip
        assert (tree / "other").read_bytes() == edit
        assert git(peer, "show", BRANCH + ":other") == "other"
        if mode in ("unsupported", "fatal"):
            assert (f.root / "rejected-option").exists()
        if copied:
            recover(f, peer, tip, conflicts, edit)
        else:
            assert f.ref(WIP + TASK) == (main if mode == "occupied" else None)
        print("managed open merge", mode, "restored copy" if copied else "retention only", flush=True)


def exercise(binary, supervisor):
    for mode in ("retained", "manual", "staged", "ignored", "occupied", "stale-head",
                 "unsupported", "fatal", "text", "bytes"):
        case(binary, supervisor, mode)


if __name__ == "__main__":
    # Simulate an old Git's unsupported option or fatal exit after collecting a real result.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import supervisor
    original = supervisor.git_capture

    def older(proc, *args, **kwargs):
        code, out, err = original(proc, *args, **kwargs)
        if proc.args[1:3] == ["merge-tree", "--write-tree"]:
            root = Path(sys.argv[sys.argv.index("--root") + 1])
            (root / "rejected-option").touch()
            forced = root / "force-code"
            status = int(forced.read_text()) if forced.exists() else 129
            return status, out, b"unsupported option"
        return code, out, err

    supervisor.git_capture = older
    raise SystemExit(supervisor.main())
