"""Run the same admitted task on either side of a fixture-only Git ref move."""
import json
import os
from pathlib import Path
import tempfile

from capacity import PI, run
from lanes import git


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        root = Path(tmp)
        repo = root / "projects/bot-cap"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        (repo / "base").write_text("seed")
        git(root, repo.name, "add", "--", "base")
        git(root, repo.name, "commit", "-qm", "seed")
        old = git(root, repo.name, "rev-parse", "HEAD").strip()
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI.replace('f.write(here.name + "\\n")',
            'f.write(here.name + (":new" if (here / "incoming/new.md").is_file() else ":absent") + "\\n")'))
        cfg = dict(projects_dir="projects", runner_id="movement", token="synthetic", free_bytes=5 << 30,
                   synthetic_session_checkouts=True, synthetic_branch_catchup=True, repos=dict(cap="projects/bot-cap"))
        tasks = ["clean", "edited", "revert", "occupied", "linked", "staged", "mixed"]
        run(binary, supervisor, root, cfg, [("first-" + key, key, True) for key in tasks])
        parent = root / "projects/sessions/bot-cap"
        (repo / "incoming").mkdir()
        (repo / "incoming/new.md").write_text("fixture addition")
        git(root, repo.name, "add", "--", "incoming/new.md")
        git(root, repo.name, "commit", "-qm", "add")
        tip = git(root, repo.name, "rev-parse", "HEAD").strip()
        common = repo / ".git"
        stat = common.stat()

        def permit(after):
            (common / "rattle-catchup").write_text(json.dumps(dict(
                runner="movement", bot="cap", admin=f"{stat.st_dev}-{stat.st_ino}", before=old, after=after,
                subtree="incoming")))

        permit(tip)
        for key in tasks:
            if key not in ("revert", "mixed"):
                git(root, repo.name, "update-ref", "refs/heads/rattle-session/cap/" + key, tip, old)
        # Identical staged deletion, but the checkout's own HEAD saw the change.
        git(root, "sessions/bot-cap/revert", "merge", "-q", "--ff-only", tip)
        git(root, "sessions/bot-cap/revert", "rm", "-q", "--", "incoming/new.md")
        for key in ("clean", "revert"):
            assert git(root, "sessions/bot-cap/" + key, "status", "--porcelain") == "D  incoming/new.md\n"
        edited = parent / "edited/base"
        before = edited.stat()
        edited.write_text("edit")
        os.utime(edited, ns=(before.st_atime_ns, before.st_mtime_ns))
        (parent / "occupied/incoming").mkdir()
        (parent / "occupied/incoming/new.md").write_text("local")
        (root / "preserve").mkdir()
        (parent / "linked/incoming").symlink_to(root / "preserve", target_is_directory=True)
        (parent / "staged/base").write_text("staged draft")
        git(root, "sessions/bot-cap/staged", "add", "--", "base")
        # Each claim is the first active worker. No negative case can pass
        # because a preceding worker kept the gate closed.
        for key in tasks[:-1]:
            run(binary, supervisor, root, cfg, [("again-" + key, key, True)])
        assert (parent / "clean/incoming/new.md").read_text() == "fixture addition"
        assert not git(root, "sessions/bot-cap/clean", "status", "--porcelain")
        assert git(root, "sessions/bot-cap/revert", "status", "--porcelain") == "D  incoming/new.md\n"
        assert edited.read_text() == "edit"
        assert (parent / "occupied/incoming/new.md").read_text() == "local"
        assert (parent / "linked/incoming").is_symlink() and not list((root / "preserve").iterdir())
        assert git(root, "sessions/bot-cap/staged", "show", ":base") == "staged draft"
        for key in ("edited", "revert", "linked", "staged"):
            assert not (parent / key / "incoming/new.md").exists()
        git(root, repo.name, "rm", "-q", "--", "base")
        git(root, repo.name, "commit", "-qm", "also remove a file")
        mixed = git(root, repo.name, "rev-parse", "HEAD").strip()
        git(root, repo.name, "update-ref", "refs/heads/rattle-session/cap/mixed", mixed, old)
        permit(mixed)
        run(binary, supervisor, root, cfg, [("mixed-only", "mixed", True)])
        assert (parent / "mixed/base").read_text() == "seed" and not (parent / "mixed/incoming").exists()
        visits = (root / "visits").read_text().splitlines()
        assert visits[len(tasks):] == [key + (":new" if key in ("clean", "occupied") else ":absent")
                                       for key in tasks], visits
    print("external branch addition applied before provider, own staged revert and occupied paths retained")
