"""Exercise a single recoverable format fault and conservative refusal paths."""
import os
from pathlib import Path
import tempfile
from gitrun import observed


def remove_empty_refs(mirror, git):
    git(mirror, "pack-refs", "--all", "--prune")
    refs = mirror / "refs"
    for part in ("heads", "tags"):
        folder = refs / part
        if folder.exists():
            folder.rmdir()
    refs.rmdir()


def exercise(binary, create, git, fixture):
    for case in ("repair", "worktree", "late", "dependent", "unpublished", "changed", "unknown", "unmarked"):
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
            root = Path(tmp)
            work = root / "repository-fixture"
            source = work / "sources/local"
            mirror = work / "mirrors/demo__local"
            base = work / "bases/demo__local"
            saved = work / "retained/demo__local.broken/original"
            create(source)
            spec = dict(full_name="demo/local", source="local", repair_mirror=case != "unmarked")

            def refresh():
                result = fixture(root, op="sync", now=1, repositories=[spec], force=True)
                return result["rows"][0]

            initial = refresh()
            assert initial["state"] == "ready", initial
            spec["repair_mirror"] = True
            inode = mirror.stat().st_ino
            revision = git(mirror, "rev-parse", "HEAD")
            assert refresh()["state"] == "ready" and mirror.stat().st_ino == inode
            assert not saved.parent.exists()
            if case == "unpublished":
                git(mirror, "update-ref", "refs/heads/unpublished", revision)
            elif case == "worktree":
                linked = work / "linked"
                git(mirror, "worktree", "add", "--detach", "-q", str(linked), "HEAD")
                (linked / "draft").write_text("unfinished")
            elif case == "dependent":
                git(work, "clone", "--shared", "-q", str(mirror), "dependent")
                alternate = work / "dependent/.git/objects/info/alternates"
                assert Path(alternate.read_text().strip()) == mirror / "objects"
            elif case == "changed":
                git(source, "commit", "--allow-empty", "-qm", "later local commit")
            remove_empty_refs(mirror, git)
            if case == "unknown":
                (mirror / "config").write_text("[core]\nrepositoryformatversion=3\n")
            config = (mirror / "config").read_bytes()
            packed = (mirror / "packed-refs").read_bytes()
            if case == "unpublished":
                assert f"{revision} refs/heads/unpublished\n".encode() in packed
            if case == "changed":
                assert git(source, "rev-parse", "HEAD") != revision
            if case == "late":
                # Register a real worktree after the initial check, while
                # the manager awaits the final local source read.
                seen = []
                linked = work / "new-worktree"

                def attach(op, env):
                    if (op["op"] == "git" and op["cwd"] == "repository-fixture/sources/local" and
                            op["args"] == ["rev-parse", "--verify", "HEAD"]):
                        seen.append("read")
                        if len(seen) == 2:
                            (mirror / "refs").mkdir()
                            git(mirror, "worktree", "add", "--detach", "-q", str(linked), "HEAD")
                            (linked / "draft").write_text("unfinished")

                req = dict(op="sync", now=1, repositories=[spec], force=True)
                reply = observed(root, binary, req, attach)
                assert len(seen) == 2
            else:
                reply = refresh()
            if case == "repair":
                assert reply["state"] == "ready", reply
                assert saved.stat().st_ino == inode and mirror.stat().st_ino != inode
                assert git(mirror, "rev-parse", "HEAD") == git(base, "rev-parse", "HEAD") == revision
                assert (saved / "config").read_bytes() == config and (saved / "packed-refs").read_bytes() == packed
                remove_empty_refs(mirror, git)
                assert "previous broken mirror" in refresh()["error"]
                assert saved.stat().st_ino == inode and not (mirror / "refs").exists()
                continue
            assert reply["state"] == "failed", (case, reply)
            if case in ("worktree", "late"):
                assert "registered worktrees" in reply["error"]
                assert (linked / "draft").read_text() == "unfinished"
            if case == "dependent":
                assert "shared object" in reply["error"]
                alternate.write_text(os.path.relpath(mirror / "objects", alternate.parent.parent) + "\n")
                assert "shared object" in refresh()["error"]
                assert git(work / "dependent", "rev-parse", "HEAD") == revision
            if case in ("changed", "unpublished"):
                assert "unpublished" in reply["error"], (case, reply["error"])
            assert mirror.stat().st_ino == inode and not saved.parent.exists()
            assert (mirror / "config").read_bytes() == config and (mirror / "packed-refs").read_bytes() == packed
            assert (mirror / "refs").exists() == (case == "late")
            assert git(base, "rev-parse", "HEAD") == revision
    print("generated mirror restoration and dependency refusals passed", flush=True)
