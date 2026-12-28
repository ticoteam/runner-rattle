"""Exercise only generated local repositories on a trusted hosted worker."""
import fcntl
import json
import os
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile

BINARY = str(Path(sys.argv[1]).resolve())
HOST = str(Path(__file__).resolve().parents[2] / "supervisor.py")


def run(root):
    projects = root / "projects"
    repo = projects / "repos" / "app"
    repo.mkdir(parents=True)
    config = dict(projects_dir="projects", runner_id="synthetic", task="task1", bot="bot",
                  repos={"bot": "projects/repos/app"}, worktrees={"bot": {}})
    spec = config["worktrees"]["bot"]

    def raw_git(cwd, *args, code=0):
        env = dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_ALLOW_PROTOCOL="file",
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        result = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, timeout=15)
        assert result.returncode == code, (args[0], result.returncode)
        return result.stdout

    def git(cwd, *args):
        return raw_git(cwd, *args).decode().strip()

    def call(*args, ok=True):
        (root / "runner.json").write_text(json.dumps(config))
        child = subprocess.run(
            [sys.executable, HOST, "--root", str(root), "--binary", BINARY, "worktree", *args],
            capture_output=True, text=True, timeout=30,
        )
        assert (child.returncode == 0) == ok, (args, child.returncode)
        if ok:
            return json.loads(child.stdout.splitlines()[-1])

    def credential(query, *args):
        (root / "runner.json").write_text(json.dumps(config))
        child = subprocess.run(
            [sys.executable, HOST, "--root", str(root), "--binary", BINARY, "git-credential", *args],
            input=query + "\n\n", capture_output=True, text=True, timeout=10, check=True,
        )
        return child.stdout

    query = "protocol=https\nhost=git.runner.invalid\npath=fixtures/demo.git"
    assert credential(query, "get") == ""
    config["fixture_git"] = True
    assert credential(query, "--bot", "bot", "get") == "username=fixture\npassword=synthetic-only\n\n"
    for operation in ("store", "erase"):
        assert credential(query, operation) == ""
    assert credential(query, "--bot", "different", "get") == ""
    assert credential(query, "--socket", "other", "get") == ""
    assert credential(query.replace("demo", "unlisted"), "get") == ""
    assert credential(query.replace("git.runner.invalid", "elsewhere.invalid"), "get") == ""
    print("offline credential fixture passed")

    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    (repo / "tracked").write_text("before")
    (repo / ".gitignore").write_text("cache-local\ntarget/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "seed")
    head = git(repo, "rev-parse", "HEAD")
    registry = projects / ".rattle-worktrees"
    os.mkfifo(registry)
    call("add", "bot", ok=False)
    assert registry.is_fifo()
    registry.unlink()
    # The offline .invalid helper has no dependence on repository-local
    # settings. Reject an unsupported checkout configuration each time.
    git_config = repo / ".git/config"
    original = git_config.read_text()
    unrelated = original + '\n[credential "https://different.invalid"]\n  helper = unused\n'
    try:
        git_config.write_text(unrelated)
        for _ in range(2):
            call("add", "bot", ok=False)
            assert credential(query, "get") == "username=fixture\npassword=synthetic-only\n\n"
            assert not credential(query.replace("git.runner.invalid", "different.invalid"), "get")
            assert git_config.read_text() == unrelated
    finally:
        git_config.write_text(original)

    # Reject untrusted paths, branches and ambiguous ownership without changing
    # any existing checkout. The symlink target stays inside the synthetic root.
    (projects / "other").mkdir()
    (projects / "link").symlink_to(projects / "other", target_is_directory=True)
    for bad in ["../out", "/abs", "repos/other", "link", "link/inner", ".git/tmp", "other"]:
        spec["path"] = bad
        call("add", "bot", ok=False)
    del spec["path"]
    for bad in ["-x", "refs/..", "@{-1}", "name with space"]:
        spec["branch"] = bad
        call("add", "bot", ok=False)
    del spec["branch"]
    config["free_bytes"] = 100
    call("add", "bot", ok=False)
    del config["free_bytes"]
    call("add", "bot", "--task", "../gone", ok=False)

    # Interrupted setup leaves an inspectable, resumable checkout.
    spec["setup_command"] = "unavailable"
    call("add", "bot", ok=False)
    ready = call("inspect", "bot")
    assert ready["checkout_state"] == "checkout_ready" and ready["setup_pending"]
    tree = root / ready["workspace_path"]
    assert (tree / ".git").is_file() and ready["head"] == head
    marker, = registry.glob("*.json")
    saved = marker.with_suffix(".saved")
    marker.rename(saved)
    os.mkfifo(marker)
    call("inspect", "bot", ok=False)
    assert marker.is_fifo()
    marker.unlink()
    marker.write_bytes(b" " * 65537)
    call("inspect", "bot", ok=False)
    assert marker.stat().st_size == 65537
    marker.unlink()
    saved.rename(marker)
    (tree / "tracked").unlink()
    spec["setup_command"] = "verify-index"
    call("setup", "bot", ok=False)
    (tree / "tracked").write_text("before")
    # The old scratch slot does not belong to this write.
    os.mkfifo(registry / "pending")
    setup = call("setup", "bot")
    assert (registry / "pending").is_fifo()
    (registry / "pending").unlink()
    assert setup["checkout_state"] == "ready" and setup["state"] == "present"
    assert call("add", "app")["link_id"] == setup["link_id"]
    assert call("inspect", "bot")["unpushed"] == 0
    call("attach", ready["path"], "--task", "another", ok=False)
    lock = os.open(projects / ".rattle-worktrees", os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        call("inspect", "bot", ok=False)
    finally:
        os.close(lock)

    # Reopened, busy, dirty, ignored and wrong-branch workspaces survive.
    call("remove", "bot", ok=False)
    config["task_closed"] = True
    config["task_busy"] = True
    call("remove", "bot", ok=False)
    config["task_busy"] = False
    # A claim can finish before its files are acknowledged. A malformed
    # publication ledger cannot be used as proof that everything is saved.
    config["synthetic_files"] = True
    ledger = root / "state-synthetic" / "artifacts.json"
    ledger.parent.mkdir(exist_ok=True, mode=0o700)
    pending = dict(bot="bot", attempt="event-1", key="file:bot:fixture", phase="upload",
                   root=ready["workspace_path"], path="reports/out.md")
    for contents in ("{", json.dumps([pending])):
        ledger.write_text(contents)
        call("remove", "bot", ok=False)
        assert tree.is_dir()
    ledger.write_text(json.dumps([dict(pending, root=pending["root"] + "-other")]))
    # Protect legacy SQL records even when the new ledger mentions a different
    # checkout. A table with a missing column cannot prove cleanup is safe.
    db = sqlite3.connect(ledger.parent / "runner.sqlite")
    try:
        db.execute("CREATE TABLE file_outbox(root TEXT)")
        call("remove", "bot", ok=False)
        assert tree.is_dir()
        with db:
            db.execute("DROP TABLE file_outbox")
            db.execute("CREATE TABLE file_outbox(key TEXT PRIMARY KEY,bot,attempt_id,root,rel,"
                       "digest,commit_sha,phase,tries,error,created)")
            db.execute("CREATE TABLE file_times(key TEXT PRIMARY KEY,modified REAL)")
            db.execute("INSERT INTO file_outbox VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (pending["key"], "bot", "original", str(root / pending["root"]), pending["path"],
                        "0"*64, "", "pending", 1, "", 12))
        call("remove", "bot", ok=False)
        assert tree.is_dir()
        with db:
            db.execute("UPDATE file_outbox SET phase='done'")
    finally:
        db.close()
    git(tree, "update-index", "--assume-unchanged", "--", "tracked")
    (tree / "tracked").write_text("hidden edit")
    call("remove", "bot", ok=False)
    assert (tree / "tracked").read_text() == "hidden edit"
    git(tree, "update-index", "--no-assume-unchanged", "--", "tracked")
    (tree / "tracked").write_text("before")
    (tree / "loose").write_text("keep")
    call("remove", "bot", ok=False)
    assert (tree / "loose").read_text() == "keep"
    (tree / "loose").unlink()
    (tree / "cache-local").write_text("keep too")
    call("remove", "bot", ok=False)
    (tree / "cache-local").unlink()
    git(tree, "switch", "-qc", "different")
    call("inspect", "bot", ok=False)
    git(tree, "switch", "-q", setup["branch"])
    (tree / "target").mkdir()
    (tree / "target" / "artifact").write_text("derived")
    (tree / "target" / ".git").mkdir()
    call("remove", "bot", ok=False)
    (tree / "target" / ".git").rmdir()
    tag = tree / "target" / "CACHEDIR.TAG"
    os.mkfifo(tag)
    call("remove", "bot", ok=False)
    assert tag.is_fifo()
    tag.unlink()
    assert call("remove", "bot")["state"] == "removed"
    assert not tree.exists()
    assert call("inspect", "bot")["state"] == "removed"
    tree.mkdir()
    (tree / "loose").write_text("do not overwrite")
    call("restore", "bot", ok=False)
    assert (tree / "loose").read_text() == "do not overwrite"
    (tree / "loose").unlink()
    tree.rmdir()
    assert call("restore", "bot")["head"] == head

    # A separate history stays available, including the original task's branch.
    (tree / "tracked").write_text("after")
    git(tree, "commit", "-qam", "local only")
    assert call("inspect", "bot")["unpushed"] == 1
    call("remove", "bot", ok=False)
    assert (tree / "tracked").read_text() == "after"
    assert (repo / "tracked").read_text() == "before"
    call("backup", "bot", ok=False)
    config["synthetic_backup"] = True
    ref = "refs/rattle/wip/task1"
    revision = git(tree, "rev-parse", "HEAD")
    assert call("backup", "bot")["backup_head"] == revision
    assert git(repo, "rev-parse", ref) == revision
    # A different writer moved the local checkpoint. A stale marker cannot
    # overwrite that writer's value or restore its unrelated revision.
    git(repo, "update-ref", ref, head, revision)
    call("backup", "bot", ok=False)
    assert git(repo, "rev-parse", ref) == head
    git(repo, "update-ref", ref, revision, head)
    git(repo, "worktree", "remove", "--", str(tree))
    git(repo, "branch", "-D", setup["branch"])
    assert call("restore", "bot")["head"] == revision
    assert (tree / "tracked").read_text() == "after"
    other = projects / "manual"
    git(repo, "worktree", "add", "-q", "-b", "external", str(other))
    attached = call("attach", "manual", "--task", "task2")
    assert attached["branch"] == "external" and attached["checkout_state"] == "ready"
    assert call("inspect", "bot", "--task", "task2")["head"] == head
    print("worktree registration, setup, cleanup and restore passed")

    # Shared uncommitted data must stay out of the room. A local clone should
    # have neither a remote nor hardlinked object files.
    (repo / "private-synthetic").write_text("untracked")
    (repo / "tracked").write_text("unstaged synthetic")
    first = root / call("personal", "roomA", "a1")["workspace_path"]
    second = root / call("personal", "roomB", "a2")["workspace_path"]
    assert first != second and (first / "tracked").read_text() == "before"
    assert not (first / "private-synthetic").exists() and not git(first, "remote")
    def objects(place):
        return {f.stat().st_ino for f in (place / ".git" / "objects").rglob("*") if f.is_file()}
    assert objects(first) and objects(first).isdisjoint(objects(repo) | objects(second))
    (first / "tracked").write_text("a1 only")
    (first / "linked").symlink_to(repo, target_is_directory=True)
    assert (second / "tracked").read_text() == "before"
    call("personal", "roomA", "a3", ok=False)
    call("discard", "roomA", "a3", ok=False)
    call("personal", "../outside", "a3", ok=False)
    ledger.write_text(json.dumps([dict(pending, root=str(first.relative_to(root)), phase="report")]))
    call("discard", "roomA", "a1", ok=False)
    assert first.is_dir()
    ledger.write_text(json.dumps([dict(pending, root=str(first.relative_to(root)), phase="done")]))
    call("discard", "roomA", "a1")
    assert not first.exists() and (repo / "tracked").read_text() == "unstaged synthetic"
    again = root / call("personal", "roomA", "a3")["workspace_path"]
    assert again == first and (again / "tracked").read_text() == "before"
    call("discard", "roomA", "a3")
    moved = second.with_name("moved")
    second.rename(moved)
    second.mkdir()
    call("discard", "roomB", "a2", ok=False)
    assert second.is_dir() and moved.is_dir()
    second.rmdir()
    moved.rename(second)
    call("discard", "roomB", "a2")
    disputed = registry / "9-synthetic-3-bot-tidy.memory"
    disputed.write_text("{}")
    call("personal", "memory-tidy", "ordinary", ok=False)
    assert disputed.read_text() == "{}"
    disputed.unlink()
    ordinary = root / call("personal", "memory-tidy", "ordinary")["workspace_path"]
    disputed.write_text("{}")
    call("discard", "memory-tidy", "ordinary", ok=False)
    assert ordinary.is_dir() and disputed.read_text() == "{}"
    disputed.unlink()
    call("discard", "memory-tidy", "ordinary")
    print("personal room isolation and safe disposal passed")
    import conflicts
    conflicts.exercise(root, config, raw_git, call)


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
    run(Path(directory))


import maintenance
maintenance.exercise(BINARY, HOST)
import session_sizes
session_sizes.exercise(BINARY, HOST)
import lanes
lanes.exercise(BINARY, HOST)
import remote
remote.exercise(BINARY, HOST)
import review
review.exercise(BINARY, HOST)
import open_idle
open_idle.exercise(BINARY, HOST)
import review_race
review_race.exercise(BINARY, HOST)
import departures
departures.exercise(BINARY, HOST)
import local_departures
local_departures.exercise(BINARY, HOST)
import space
space.exercise(BINARY, HOST)
import archives
archives.exercise(BINARY, HOST)
import archive_restart
archive_restart.exercise(BINARY, HOST)
import release
release.exercise(BINARY, HOST)
import rebased
rebased.exercise(BINARY, HOST)
import branches
branches.exercise(BINARY, HOST)
import guidance
guidance.exercise(BINARY, HOST)
import fallback
fallback.exercise(BINARY, HOST)
import memory
memory.exercise(BINARY, HOST)
import personal
personal.exercise(BINARY, HOST)
import checkout_wait
checkout_wait.exercise(BINARY)
import checkout_locks
checkout_locks.exercise(BINARY)
import copy_owners
copy_owners.exercise(BINARY, HOST)
import notes
notes.exercise(BINARY, HOST)
import call_memory
call_memory.exercise(BINARY, HOST)
import capacity
capacity.exercise(BINARY, HOST)
import movement
movement.exercise(BINARY, HOST)
import initialization
initialization.exercise(BINARY, HOST)
