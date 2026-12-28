"""Interrupt a disposable clone at the boundary before the Git request runs."""
from pathlib import Path
import tempfile

from gitrun import observed


class InterruptedClone(Exception):
    pass


def before_clone(op):
    if op["op"] == "git" and op["cwd"] == "repository-fixture/mirrors/demo__local":
        if op["args"] == ["clone", "-q", "--no-local", "--", ".", "../../bases/demo__local"]:
            raise InterruptedClone


def exercise(binary, create, git, fixture):
    for case in ("empty", "metadata", "origin", "draft", "moved", "changed", "unknown", "registration"):
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
            root = Path(tmp)
            work = root / "repository-fixture"
            source = work / "sources/local"
            create(source)
            spec = dict(full_name="demo/local", source="local", recover_partial=True)
            req = dict(op="sync", now=1, repositories=[spec], force=True)
            base = work / "bases/demo__local"
            start = work / "demo__local.clone-start"
            saved = work / "retained/demo__local.partial/original"
            try:
                observed(root, binary, req, lambda op, env: None, before_action=before_clone)
            except InterruptedClone:
                pass
            else:
                raise AssertionError("missing generated base clone")
            assert start.is_file() and not base.exists()
            receipt = start.read_bytes()
            base.mkdir()
            original = base.stat().st_ino
            if case != "empty":
                git(base, "init", "-q", "-b", "main")
                git(base, "remote", "add", "tico-mirror", "../../mirrors/demo__local")
            if case == "origin":
                git(base, "remote", "add", "origin", "../../sources/local")
            elif case == "draft":
                (base / "draft").write_text("work in progress")
            elif case == "moved":
                config = base / ".git/config"
                config.rename(work / "copy")
                config.symlink_to(work / "copy")
            elif case == "changed":
                git(source, "commit", "--allow-empty", "-qm", "new source")
            elif case == "unknown":
                start.rename(work / "untrusted-start")
            elif case == "registration":
                (base / ".git/worktrees").mkdir()
            result = fixture(root, **req)["rows"][0]
            if case in ("empty", "metadata"):
                assert result["state"] == "ready", result
                assert (base / ".git/tico-clone-receipt").read_bytes() == receipt and not start.exists()
                assert saved.stat().st_ino == original and base.stat().st_ino != original
                assert (base / "data.txt").read_text() == "first"
                assert fixture(root, **req)["rows"][0]["state"] == "ready"
            else:
                assert result["state"] == "failed", case
                assert base.stat().st_ino == original and not saved.parent.exists()
                if case != "unknown":
                    assert start.read_bytes() == receipt
                if case == "draft":
                    assert (base / "draft").read_text() == "work in progress"
                if case == "moved":
                    assert (base / ".git/config").is_symlink()
    print("unfinished generated clone retained and retried, ambiguous copies untouched", flush=True)
