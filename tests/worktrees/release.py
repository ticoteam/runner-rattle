"""The release path may relocate a clean generated worktree without deleting it."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from maintenance import Hub
from restart import crash

CLOSED = ("closed", "closing", "protected")


class Releases(Hub):
    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            links = [dict(spec, id=key, owner="bot:pi", task_status="closed" if key in CLOSED else "open",
                          detail=dict(release_requested=key != "detail" and key not in CLOSED))
                     for key, spec in self.server.links.items()]
            return self.answer(dict(worktrees=links))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or "{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        rows = body.get("worktrees", [])
        if rows:
            hub.rows = {r["link_id"]: r for r in rows}
            if hub.rows["clean"]["state"] == "removed" and hub.rows["closed"]["state"] == "removed":
                hub.done.set()
                return self.answer(dict(turns_at_once=1))
        return self.answer(dict(turns_at_once=1, worktree_actions=[
            dict(action="remove", link_id=key, release=key != "action" and key not in CLOSED)
            for key in hub.links]))


class Interrupt(Releases):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, worktree_actions=[
                dict(action="remove", link_id="clean", release=True)]))
        self.answer({})


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        root = Path(temp)
        base = root / "projects/repos/fixture"
        base.mkdir(parents=True)
        env = dict(PATH="/usr/bin:/bin", HOME=temp, GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                   GIT_AUTHOR_NAME="Synthetic", GIT_AUTHOR_EMAIL="synthetic@example.invalid",
                   GIT_COMMITTER_NAME="Synthetic", GIT_COMMITTER_EMAIL="synthetic@example.invalid")

        def git(cwd, *args, status=0):
            reply = subprocess.run(["/usr/bin/git", *args], cwd=cwd, env=env, capture_output=True, timeout=6)
            assert reply.returncode == status, (args[0], reply.returncode)
            return reply.stdout

        git(base, "init", "-q", "-b", "main")
        (base / "tracked").write_bytes(b"seed\n")
        (base / ".gitignore").write_text("target/\n")
        git(base, "add", "--", "tracked", ".gitignore")
        git(base, "commit", "-qm", "seed")
        keys = [*CLOSED, "action", "detail", "policy", "same", "late", "blocked", "ahead", "merge", "raw", "clean"]
        links = {key: dict(task_id=key, link_id=key, repo="pi", bot="pi", branch=f"test/{key}",
                           allow_release=key != "policy", path=f"tasks/release/{key}") for key in keys}
        config = dict(projects_dir="projects", runner_id="release", token="synthetic",
                      repos=dict(pi="projects/repos/fixture"), synthetic_worktree_links=links,
                      synthetic_backup=True, closed_tasks=dict.fromkeys(CLOSED, True))
        settings = root / "runner.json"
        paths = {key: root / "projects" / spec["path"] for key, spec in links.items()}
        args = ["--root", root, "--binary", binary]

        def worktree(key, operation, ok=True):
            settings.write_text(json.dumps(dict(config, bot="pi", task=key, worktrees=dict(pi=links[key]))))
            result = subprocess.run([sys.executable, supervisor, *args, "worktree", operation, "pi"],
                                    capture_output=True, text=True, timeout=10)
            assert (result.returncode == 0) == ok, (key, operation, result.returncode)
            if not ok:
                return None
            return json.loads(result.stdout.splitlines()[-1])

        for key in keys:
            worktree(key, "add")
        identity = paths["clean"].stat().st_ino
        same = paths["same"] / "tracked"
        old = same.stat()
        same.write_bytes(b"work\n")
        os.utime(same, ns=(old.st_atime_ns, old.st_mtime_ns))
        protected = paths["protected"] / "target/.rattle-preserve"
        protected.parent.mkdir()
        protected.write_text("keep this")
        git(paths["ahead"], "commit", "--allow-empty", "-qm", "local only")
        (base / "tracked").write_text("main\n")
        git(base, "commit", "-qam", "main")
        git(base, "checkout", "-qb", "incoming")
        raw = os.fsdecode(b"other-\xff")
        (base / raw).write_bytes(b"incoming")
        git(base, "add", "--", raw)
        git(base, "commit", "-qm", "incoming")
        git(base, "checkout", "-q", "main")

        def snapshot(tree):
            return (git(tree, "rev-parse", "MERGE_HEAD"), git(tree, "ls-files", "--stage", "-z"),
                    {p.name: p.read_bytes() for p in tree.iterdir()})

        before = {}
        for key, branch in (("merge", "main"), ("raw", "incoming")):
            path = paths[key]
            (path / "tracked").write_text("branch\n")
            git(path, "commit", "-qam", "task")
            git(path, "merge", "--no-edit", branch, status=1)
            assert b"<<<<<<<" in (path / "tracked").read_bytes()
            before[key] = snapshot(path)
        assert b"other-\xff" in before["raw"][1]
        with ThreadingHTTPServer(("127.0.0.1", 0), Releases) as hub:
            hub.done, hub.rows, hub.links = threading.Event(), {}, links
            config["url"] = f"http://127.0.0.1:{hub.server_port}"
            settings.write_text(json.dumps(config))
            threading.Thread(target=hub.serve_forever, daemon=True).start()
            wrapper = Path(__file__).with_name("interleave.py")
            runner = subprocess.Popen([sys.executable, wrapper, *args, "run"], stdout=subprocess.DEVNULL)
            try:
                assert hub.done.wait(25), (runner.poll(), hub.rows)
            finally:
                runner.terminate()
                assert runner.wait(timeout=12) == 0
                hub.shutdown()
        assert all((root / f"injected-{name}").is_file() for name in ["closed", "late", "blocked"])
        assert not paths["closed"].exists() and not paths["clean"].exists()
        for key in ("action", "detail", "policy"):
            assert paths[key].is_dir() and "error" not in hub.rows[key]
        for key in ("same", "late", "blocked", "ahead", "merge", "raw", "closing", "protected"):
            assert hub.rows[key].get("error"), key
        assert protected.read_text() == "keep this"
        assert not git(base, "for-each-ref", "refs/rattle/wip")
        for key in ("same", "late", "closing"):
            assert (paths[key] / "tracked").read_bytes() == b"work\n"
        for key in before:
            assert snapshot(paths[key]) == before[key]
        held = paths["blocked"].parent / ".left-behind"
        changed, = held.glob("blocked-*/checkout")
        assert (changed / "tracked").read_bytes() == b"work\n"
        assert (paths["blocked"] / "other").read_text() == "new occupant"
        clean, = held.glob("clean-*/checkout")
        assert clean.stat().st_ino == identity
        original = clean.with_name("original")
        clean.rename(original)
        clean.mkdir()
        draft = clean / "draft"
        draft.write_text("different occupant")
        owner = clean.stat().st_ino
        # A later close cannot authorize the new occupant or transfer the
        # parked identity. Reopening cannot make it the restored checkout.
        config["closed_tasks"]["clean"] = True
        assert worktree("clean", "remove")["state"] == "removed"
        assert draft.read_text() == "different occupant" and clean.stat().st_ino == owner
        assert (original / ".git").is_file() and original.stat().st_ino == identity
        del config["closed_tasks"]["clean"]
        worktree("clean", "restore", ok=False)
        assert draft.read_text() == "different occupant" and not paths["clean"].exists()
        other = clean.with_name("unrelated")
        clean.rename(other)
        clean.symlink_to(other, target_is_directory=True)
        worktree("clean", "restore", ok=False)
        assert clean.is_symlink() and other.stat().st_ino == owner
        assert (other / "draft").read_text() == "different occupant" and not paths["clean"].exists()
        clean.unlink()
        original.rename(clean)
        assert worktree("clean", "restore")["state"] == "present"
        assert paths["clean"].stat().st_ino == identity and not clean.exists()
        assert (other / "draft").read_text() == "different occupant"
        print("parked checkout identity, substituted directory and link preservation passed")
        for stage in ("before", "after"):
            pause = root / f"pause-{stage}"
            pause.touch()
            with ThreadingHTTPServer(("127.0.0.1", 0), Interrupt) as hub:
                hub.links = {"clean": links["clean"]}
                config["url"] = f"http://127.0.0.1:{hub.server_port}"
                settings.write_text(json.dumps(config))
                threading.Thread(target=hub.serve_forever, daemon=True).start()
                runner = subprocess.Popen([sys.executable, wrapper, *args, "run"], stdout=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic() + 16
                    while not (root / f"reached-{stage}").exists():
                        assert runner.poll() is None and time.monotonic() < deadline, stage
                        time.sleep(.02)
                    crash(runner, Path(binary).resolve())
                finally:
                    if runner.poll() is None:
                        runner.terminate()
                        runner.wait(timeout=12)
                    hub.shutdown()
                    pause.unlink()
            marker = root / "projects/.rattle-worktrees/5-clean-2-pi.json"
            saved = json.loads(marker.read_text())
            parked = held / saved["release_slot"] / "checkout"
            owner = paths["clean"] if stage == "before" else parked
            assert paths["clean"].exists() != parked.exists()
            assert owner.stat().st_ino == identity and (owner / "tracked").read_bytes() == b"seed\n"
            assert (owner / ".git").is_file()
            assert worktree("clean", "restore")["state"] == "present"
            assert "release_slot" not in json.loads(marker.read_text())
            assert paths["clean"].stat().st_ino == identity and not parked.exists()
            assert (other / "draft").read_text() == "different occupant"
        print("owned runner SIGKILL before and after a registered worktree move recovered the same inode")
        print("open release, same-size edits, rollback, occupied path, merged paths and closed cleanup passed")
