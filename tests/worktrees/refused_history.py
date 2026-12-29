"""Disposable local peers. Only the fixture can transfer commits between disks."""
from pathlib import Path
import subprocess


WIP = "refs/rattle/wip/move"
BRANCH = "refs/heads/task/move"
SHARED = "refs/rattle/published/move"
DRAFTS = {"schema.d.ts": b"export type A = 1;\n", "ci-results/junit.xml": b"<testsuite/>\n",
          "notes.local.md": b"notes\x00and edits\n", "node_modules/pkg/index.js": b"x\n"}


def start(disk, git):
    disk.base.mkdir()
    git(disk.base, "init", "-q", "-b", "main")
    (disk.base / ".gitignore").write_text("schema.d.ts\nci-results/\n*.local.md\nnode_modules/\n")
    git(disk.base, "add", ".gitignore")
    git(disk.base, "commit", "-qm", "seed")
    seed = git(disk.base, "rev-parse", "HEAD")
    assert disk.call("add")["head"] == seed
    return seed


def amended(Disk, fresh, git):
    with fresh() as original, fresh() as outside, fresh() as ordinary, fresh() as rescue:
        disk = Disk(original)
        seed = start(disk, git)
        peer = Path(outside) / "peer.git"
        git(outside, "init", "-q", "--bare", "-b", "main", str(peer))
        published = disk.commit("one.txt")
        git(disk.tree, "push", "-q", str(peer), "main:main", f"HEAD:{BRANCH}")
        (disk.tree / "one.txt").write_text("one, reworked\n")
        git(disk.tree, "commit", "-qa", "--amend", "-m", "one, reworked")
        tip = git(disk.tree, "rev-parse", "HEAD")
        assert tip != published and not git(disk.tree, "remote")
        try:
            git(disk.tree, "push", "--porcelain", str(peer), f"HEAD:{BRANCH}")
        except subprocess.CalledProcessError as refused:
            assert "(non-fast-forward)" in refused.stdout, refused.stdout
        else:
            raise AssertionError("peer accepted a rewritten history")
        assert git(peer, "rev-parse", BRANCH) == published
        assert disk.call("backup")["backup_head"] == disk.ref(WIP) == tip
        disk.call("remove", ok=False, closed=True, refusal="Kept worktree with separate history")
        assert git(disk.tree, "status", "--porcelain") == ""
        assert git(disk.tree, "rev-parse", "HEAD") == disk.ref(BRANCH) == tip

        # Simulate transfer without giving the runner any remote or network access.
        git(disk.base, "push", "-q", str(peer), f"{WIP}:{WIP}")
        assert git(peer, "rev-parse", BRANCH) == published and git(peer, "rev-parse", WIP) == tip
        for folder, both in ((ordinary, True), (rescue, False)):
            new = Disk(folder)
            git(new.base.parent, "clone", "-q", "--no-local", "--single-branch", "--no-tags",
                "--branch", "main", "--", str(peer), "app")
            git(new.base, "remote", "remove", "origin")
            refs = [f"{WIP}:{WIP}"]
            if both:
                refs.append(f"{BRANCH}:{SHARED}")
            git(new.base, "fetch", "-q", "--no-tags", "--no-write-fetch-head", str(peer), *refs)
            assert new.ref(BRANCH) is None and not git(new.base, "remote")
            # Ordinary recovery must not replace the published task branch.
            # A separate rescue disk has only the published main floor and WIP.
            policy = dict(branch="task/move", published_head=published if both else seed)
            if not both:
                new.link["branch"] = policy["new_branch"] = "task/rescue"
            new.link["recovery"] = policy
            row = new.call("restore")
            assert new.ref(WIP) == tip and new.ref(SHARED) == (published if both else None)
            if both:
                assert row["head"] == published and row["snapshot_skipped"] == tip
            else:
                assert row["head"] == row["backup_head"] == tip and new.ref(BRANCH) is None
                assert git(new.tree, "rev-parse", "HEAD") == tip
                assert (new.tree / "one.txt").read_bytes() == b"one, reworked\n"
                assert published not in git(new.tree, "rev-list", "--all").splitlines()
        assert git(peer, "rev-parse", BRANCH) == published
        assert disk.ref(BRANCH) == tip and (disk.tree / "one.txt").read_bytes() == b"one, reworked\n"


def ignored(Disk, fresh, git):
    for own in (False, True):
        with fresh() as folder:
            disk = Disk(folder)
            head = start(disk, git)
            for name, content in DRAFTS.items():
                path = disk.tree / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            if own:
                status = disk.call("inspect")
                assert status["kept_ignored"] and not status["dirty"] and status["unpushed"] == 0
                disk.call("remove", ok=False, closed=True, refusal="Kept worktree with ignored files")
            else:
                head = disk.commit("one.txt")
                (disk.tree / "two.txt").write_bytes(b"loose draft\n")
                # A conflicting local copy causes an actual runner save failure.
                other = git(disk.base, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "other")
                git(disk.base, "update-ref", WIP, other)
                disk.call("backup", ok=False, refusal="Saved copy holds other work")
                disk.call("remove", ok=False, closed=True, refusal="Kept worktree with local changes")
                assert disk.ref(WIP) == other and (disk.tree / "two.txt").read_bytes() == b"loose draft\n"
            assert git(disk.tree, "rev-parse", "HEAD") == disk.ref(BRANCH) == head
            assert all((disk.tree / name).read_bytes() == data for name, data in DRAFTS.items())
            if own:
                # Carry the same files away intact to demonstrate the sole blocker.
                kept = disk.root / "kept"
                kept.mkdir()
                for item in ("schema.d.ts", "ci-results", "notes.local.md", "node_modules"):
                    (disk.tree / item).rename(kept / item)
                disk.call("remove", closed=True)
                assert not disk.tree.exists()


def exercise(Disk, fresh, git):
    amended(Disk, fresh, git)
    ignored(Disk, fresh, git)
    print("refused history: branch unchanged, amended WIP rescued, failed save and local drafts kept")
