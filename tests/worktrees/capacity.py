"""Count generated Git registrations, distinguishing empty session slots."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint

PI = r'''
import json, os, pathlib, sys
home = pathlib.Path(os.environ["HOME"])
for line in sys.stdin:
    if json.loads(line).get("type") != "prompt":
        continue
    here = pathlib.Path.cwd()
    assert here.parent == home / "projects/sessions/bot-cap" and (here / ".git").is_file()
    with (home / "visits").open("a") as f:
        f.write(here.name + "\n")
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
'''


class Capacity(Endpoint):
    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.index >= len(hub.jobs) or hub.index != len(hub.done):
                return self.answer({})
            key, task, _ = hub.jobs[hub.index]
            hub.index += 1
            return self.answer(dict(attempt=dict(id=key, bot="cap", task=dict(id=task), lane=f"task:{task}",
                config=dict(runtime="pi"), prompt="task", lease_seconds=90)))
        key = self.path.split("/")[-2]
        if self.path.endswith("/started"):
            hub.started.append(key)
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[key] = body["outcome"]
            if len(hub.done) == len(hub.jobs):
                hub.finished.set()
        self.answer({})


def run(binary, supervisor, root, cfg, jobs):
    with ThreadingHTTPServer(("127.0.0.1", 0), Capacity) as hub:
        cfg["url"] = f"http://127.0.0.1:{hub.server_port}"
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.jobs, hub.index, hub.done, hub.started, hub.finished = jobs, 0, {}, [], threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(26), (runner.poll(), hub.index, hub.started, hub.done)
            assert hub.started == [key for key, _, ok in jobs if ok], hub.started
            assert hub.done == {key: "completed" if ok else "failed" for key, _, ok in jobs}, hub.done
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        root = Path(tmp)
        repo = root / "projects/bot-cap"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        git(root, repo.name, "commit", "--allow-empty", "-qm", "seed")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        cfg = dict(projects_dir="projects", runner_id="capacity", token="synthetic",
                   repos=dict(cap="projects/bot-cap"), synthetic_session_checkouts=True, free_bytes=5 << 30)
        parent = root / "projects/sessions/bot-cap"
        parent.mkdir(parents=True)
        for n in range(30):
            (parent / f"empty-{n}").mkdir()
        (parent / ".evicted-left/.git").mkdir(parents=True)
        unrelated = parent / ".evicted-next/draft"
        unrelated.parent.mkdir()
        unrelated.write_text("unowned")
        (parent / "alias").symlink_to(repo, target_is_directory=True)
        run(binary, supervisor, root, cfg, [("create", "kept", True)])
        kept = (parent / "kept").stat().st_ino
        cfg["free_bytes"] = 4 << 30
        run(binary, supervisor, root, cfg, [("reuse", "kept", True), ("low", "next", False)])
        assert not (parent / "next").exists()
        assert not git(root, repo.name, "branch", "--list", "rattle-session/cap/next")
        for n in range(27):
            git(root, repo.name, "worktree", "add", "-q", "--detach", "--",
                f"../sessions/bot-cap/other-{n}", "HEAD")
        cfg["free_bytes"] = 5 << 30
        run(binary, supervisor, root, cfg, [("boundary", "next", True), ("last", "last", True),
                                             ("full", "blocked", False), ("again", "kept", True),
                                             ("reuse-next", "next", True)])
        assert (parent / "kept").stat().st_ino == kept
        assert not (parent / "blocked").exists()
        assert not git(root, repo.name, "branch", "--list", "rattle-session/cap/blocked")
        assert git(root, repo.name, "worktree", "list", "--porcelain").count("worktree ") == 31
        assert (root / "visits").read_text().splitlines() == ["kept", "kept", "next", "last", "kept", "next"]
        assert unrelated.read_text() == "unowned"
        assert all((parent / f"empty-{n}").is_dir() for n in range(30))
        assert (parent / "alias").is_symlink() and (parent / ".evicted-left/.git").is_dir()
        # Keep a staged draft and a later unstaged version at the oldest
        # checkout. Only the next clean, closed registration can be freed.
        draft = parent / "kept/draft"
        draft.write_text("staged")
        git(root, "sessions/bot-cap/kept", "add", "--", "draft")
        draft.write_text("working")
        for i, key in enumerate(("kept", "next", "last"), 1000):
            os.utime(parent / key, (i, i))
        cfg["closed_tasks"] = dict(kept=True, next=True, last=True)
        cfg["synthetic_session_cap"] = dict(apply=True, held=["next", "last"])
        run(binary, supervisor, root, cfg, [("held", "blocked", False)])
        assert all((parent / key / ".git").exists() for key in ("kept", "next", "last"))
        cfg["synthetic_session_cap"]["held"] = []
        head = git(root, "sessions/bot-cap/next", "rev-parse", "HEAD")
        run(binary, supervisor, root, cfg, [("eligible", "blocked", True)])
        assert not (parent / "next").exists()
        assert unrelated.read_text() == "unowned"
        assert (parent / "blocked/.git").is_file() and (parent / "last/.git").is_file()
        assert (parent / "kept").stat().st_ino == kept and draft.read_text() == "working"
        assert git(root, "sessions/bot-cap/kept", "show", ":draft") == "staged"
        assert all((parent / f"other-{n}/.git").exists() for n in range(27))
        assert git(root, repo.name, "rev-parse", "refs/heads/rattle-session/cap/next") == head
        cfg.update(bot="cap", task="blocked", closed_tasks=dict(blocked=True))
        (root / "runner.json").write_text(json.dumps(cfg))
        for operation, key in (("remove", "blocked"), ("restore", "next")):
            subprocess.run([sys.executable, supervisor, "--root", root, "--binary", binary, "worktree",
                            operation, "cap", "--task", key], check=True, timeout=12, stdout=subprocess.DEVNULL)
        assert git(root, "sessions/bot-cap/next", "rev-parse", "HEAD") == head
        assert unrelated.read_text() == "unowned"
        assert not (parent / "blocked").exists() and draft.read_text() == "working"
        assert (root / "visits").read_text().splitlines()[-1] == "blocked"
    print("cap eligibility, staged and loose version preservation and same-head restore passed")
    print("session cap, existing checkout reuse, empty siblings and 4/5 GiB floor passed")
