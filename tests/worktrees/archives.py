"""A tracked-only local archive is independent of linked-worktree removal."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from space import Low


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          ThreadingHTTPServer(("127.0.0.1", 0), Low) as hub):
        root = Path(tmp)
        base = root / "projects/bot-away"
        base.mkdir(parents=True)
        git(root, base.name, "init", "-q", "-b", "main")
        committed = b"\0\xffprior version\n"
        staged = b"\xfeindex\0version\n"
        working = b"\0\xfdworking version\n"
        (base / "draft.bin").write_bytes(committed)
        git(root, base.name, "add", "--", "draft.bin")
        git(root, base.name, "commit", "-qm", "seed")
        seed = git(root, base.name, "rev-parse", "HEAD").strip()
        settings = root / "runner.json"
        args = [sys.executable, supervisor, "--root", root, "--binary", binary]
        cfg = dict(runner_id="archives", token="synthetic", projects_dir="projects",
                   repos=dict(away="projects/bot-away"), synthetic_session_checkouts=True, closed_tasks={},
                   url=f"http://127.0.0.1:{hub.server_port}", synthetic_session_archives=True,
                   synthetic_session_departures=dict(apply=True, local_batches=True, held=[],
                       low_space=dict(target_payload_bytes=4096)))
        prefix = "refs/rattle/session-wip/archives/away/"
        keys = ("tracked", "occupied", "untracked", "stale", "unlisted", "linked")
        heads, paths, inodes = {}, {}, {}
        for key in keys:
            rel = f"sessions/bot-away/{key}"
            cfg["closed_tasks"][key] = True
            spec = dict(link_id=f"session-away-{key}", branch=f"rattle-session/away/{key}", path=rel)
            settings.write_text(json.dumps(dict(cfg, bot="away", task=key, worktrees=dict(away=spec))))
            subprocess.run([*args, "worktree", "add", "away"], timeout=10, check=True, capture_output=True)
            git(root, rel, "commit", "--allow-empty", "-qm", "unsynced " + key)
            heads[key] = git(root, rel, "rev-parse", "HEAD").strip()
            path = paths[key] = root / "projects" / rel
            inodes[key] = path.stat().st_ino
            (path / "draft.bin").write_bytes(staged)
            git(root, rel, "add", "--", "draft.bin")
            (path / "draft.bin").write_bytes(working)
            if key == "occupied":
                git(root, base.name, "update-ref", prefix + key, seed, "0" * 40)
            elif key == "untracked":
                (path / "loose").write_text("unsaved")
            elif key == "linked":
                os.link(path / "draft.bin", root / "other-link")
            admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
            for item in (path, admin / "index", admin / "logs/HEAD"):
                os.utime(item, (1000, 1000))
        allowed = dict(heads, stale=seed)
        del allowed["unlisted"]
        info = (base / ".git").stat()
        (base / ".git/rattle-archive").write_text(json.dumps(dict(
            runner="archives", bot="away", admin=f"{info.st_dev}-{info.st_ino}", tasks=allowed)))
        settings.write_text(json.dumps(cfg))
        hub.started, hub.reads, hub.asked = threading.Event(), 0, False
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([*args, "run"], stdout=subprocess.DEVNULL)
        report = root / "state-archives/departures.json"
        try:
            deadline = time.monotonic() + 12
            while not report.exists():
                assert runner.poll() is None and time.monotonic() < deadline, hub.reads
                time.sleep(.02)
            assert json.loads(report.read_text()) == []
            assert not (root / "state-archives/session-space.json").exists()
        finally:
            runner.terminate()
            assert runner.wait(timeout=12) == 0
            hub.shutdown()
        assert not hub.asked
        names = git(root, base.name, "for-each-ref", "--format=%(refname)", "refs/rattle/session-wip")
        assert names.splitlines() == [prefix + "occupied", prefix + "tracked"], names
        assert git(root, base.name, "rev-parse", prefix + "occupied").strip() == seed
        assert not git(root, base.name, "for-each-ref", "refs/stash")
        assert git(root, base.name, "rev-parse", prefix + "tracked^1").strip() == heads["tracked"]

        def read(folder, ref):
            return subprocess.check_output(["/usr/bin/git", "show", ref + ":draft.bin"], cwd=folder, timeout=6,
                stderr=subprocess.DEVNULL, env=dict(PATH="/usr/bin:/bin", HOME=str(root),
                    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file"))

        assert read(base, prefix + "tracked^1") == committed
        assert read(base, prefix + "tracked^2") == staged
        assert read(base, prefix + "tracked") == working
        for key, path in paths.items():
            assert path.stat().st_ino == inodes[key] and (path / "draft.bin").read_bytes() == working
            assert read(path, "") == staged
            assert git(root, base.name, "rev-parse", f"refs/heads/rattle-session/away/{key}").strip() == heads[key]
        assert (paths["untracked"] / "loose").read_text() == "unsaved"
        assert (root / "other-link").read_bytes() == working
    print("local archive recovers binary head, index and edits, retains occupied ref and original directories")
