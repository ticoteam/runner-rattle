"""Distinguish a complete creation from interrupted or intentionally locked trees."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from capacity import PI, run
from lanes import git


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        root = Path(tmp)
        repo = root / "projects/bot-cap"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        for name in ("before", "partial", "missing"):
            (repo / name).write_text("x" * 4096)
        git(root, repo.name, "add", "--", "before", "partial", "missing")
        git(root, repo.name, "commit", "-qm", "seed")
        old = git(root, repo.name, "rev-parse", "HEAD")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        cfg = dict(projects_dir="projects", runner_id="initial", token="synthetic", free_bytes=5 << 30,
                   repos=dict(cap="projects/bot-cap"), synthetic_session_checkouts=True,
                   synthetic_repair_initializing=True)
        folders = root / "projects/sessions/bot-cap"
        keys = ("whole", "partial", "retained", "ignored")
        run(binary, supervisor, root, cfg, [("prepare-" + name, name, True) for name in keys])
        admins = {name: Path(git(root, "sessions/bot-cap/" + name, "rev-parse",
                                 "--absolute-git-dir").strip()) for name in keys}
        assert all(admin.parent == repo / ".git/worktrees" for admin in admins.values())

        def remove(task, ok=False):
            settings = dict(cfg, bot="cap", task=task, closed_tasks={task: True})
            (root / "runner.json").write_text(json.dumps(settings))
            p = subprocess.run([sys.executable, supervisor, "--root", root, "--binary", binary, "worktree",
                                "remove", "cap", "--task", task], capture_output=True, timeout=10)
            assert (p.returncode == 0) == ok, (task, p.returncode)

        lock = admins["whole"] / "locked"
        lock.write_text("initializing")
        cfg["synthetic_repair_initializing"] = False
        run(binary, supervisor, root, cfg, [("disabled", "whole", False)])
        assert lock.read_text() == "initializing"
        cfg["synthetic_repair_initializing"] = True
        run(binary, supervisor, root, cfg, [("resumed", "whole", True)])
        assert not lock.exists()
        lock.write_text("initializing\n")
        remove("whole", True)
        assert not (folders / "whole").exists() and not lock.exists()

        retained = admins["retained"] / "locked"
        retained.write_text("keep for review")
        remove("retained")
        assert retained.read_text() == "keep for review"
        ignored = admins["ignored"] / "locked"
        ignored.write_text("initializing")
        (repo / ".git/info/exclude").write_text("target/\n")
        (folders / "ignored/target").mkdir()
        (folders / "ignored/target/draft").write_text("private")
        remove("ignored")
        assert ignored.read_text() == "initializing"
        assert (folders / "ignored/target/draft").read_text() == "private"

        incomplete = folders / "partial"
        admin = admins["partial"]
        (admin / "locked").write_text("initializing")
        (admin / "index").unlink()
        (admin / "index.lock").touch()
        (incomplete / "before").chmod(0o755)
        (incomplete / "partial").write_text("x" * 1000)
        (incomplete / "missing").unlink()
        run(binary, supervisor, root, cfg, [("noindex", "partial", False)])
        remove("partial")
        assert (admin / "index.lock").is_file()
        (admin / "index.lock").unlink()
        run(binary, supervisor, root, cfg, [("cut", "partial", False), ("kept", "retained", False),
                                          ("local", "ignored", False)])
        remove("partial")
        assert not (admin / "index").exists() and (admin / "locked").read_text() == "initializing"
        assert (incomplete / "before").stat().st_mode & 0o111
        assert (incomplete / "partial").read_text() == "x" * 1000
        assert not (incomplete / "missing").exists()
        assert git(root, repo.name, "rev-parse", "refs/heads/rattle-session/cap/partial") == old
        # The generated repo guard refuses a FIFO before git worktree list
        # could open it. Leave the exact special file untouched.
        retained.unlink()
        os.mkfifo(retained)
        run(binary, supervisor, root, cfg, [("pipe", "retained", False)])
        remove("retained")
        assert retained.is_fifo()
        assert (root / "visits").read_text().splitlines() == [*keys, "whole"]
    print("stopped Git checkout refused, complete initialization resumed, index and owner locks retained")
