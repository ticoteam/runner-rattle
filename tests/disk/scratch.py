"""Old scratch clones in a generated disk fixture.

Every repository, worktree, marker and sign-in name is created here, below a
private temporary directory. The only origin is a generated local repository.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


SOURCE = Path(__file__).resolve().parents[2]
LATE = "disk-fixture/tmp/tico-qa-late/repo"


def during():
    """Run the supervisor, returning a missing worktree after the second survey."""
    sys.path.insert(0, str(SOURCE))
    import supervisor
    real = supervisor.Processes.action
    seen = [0]

    def action(self, request):
        answer = real(self, request)
        if (request["op"] == "git" and request["cwd"] == LATE and request["args"][0] == "rev-list" and
                answer.get("text", "").strip() == "0"):
            seen[0] += 1
            if seen[0] == 2:
                worktree = self.root / "disk-fixture/workspace/elsewhere"
                worktree.mkdir(parents=True)
                (worktree / ".git").write_text(f"gitdir: {self.root / LATE}/.git/worktrees/elsewhere\n")
        return answer

    supervisor.Processes.action = action
    sys.exit(supervisor.main())


if sys.argv[1:2] == ["--root"]:
    during()


GB = 1024**3
NOW = int(time.time())
HOUR = 3600
DAY = 24 * HOUR
BINARY = str(Path(sys.argv[1]).resolve())
SEAL = "disposable-scratch-clone-v1"
BASE = dict(total_bytes=100 * GB, free_bytes=GB, now=NOW, held=[], mounts=[], keep=[],
            assigned=[], worktrees=[], shared=[], scratch_clones=True)
TRACKED = ["src/main.ts", "src/token.ts", "src/lib/tokenize.test.ts", "src/token/README",
           "backend/credentials.py", "baselines/ruff/backend/credentials.py.json",
           "docs/credentials.md", "src/credentials.ts", "src/credentials.rs", "src/credentials/mod.rs"]
IGNORED = ["node_modules/jose/dist/jwk/token.js", "node_modules/js-tokens/package.json",
           "backend/__pycache__/credentials.cpython-315.pyc"]


def git(where, *args):
    env = dict(PATH="/usr/bin:/bin", HOME="/nonexistent", GIT_ALLOW_PROTOCOL="file",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Synthetic", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Synthetic", GIT_COMMITTER_EMAIL="fixture@example.invalid")
    proc = subprocess.run(["git", *args], cwd=where, env=env, capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, f"local Git fixture {args[0]} failed"
    return proc.stdout


def write(path, content="abc"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def prep(root):
    fixture = root / "disk-fixture"
    write(fixture / ".synthetic", "disposable-disk-fixture-v1")
    write(fixture / "home/.ssh/config")
    origin = fixture / "origins/source"
    for name in TRACKED:
        write(origin / name)
    write(origin / ".gitignore", "node_modules/\n__pycache__/\nprivate-output\n")
    git(origin, "init", "-q", "-b", "main")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "seed")
    return fixture


def age(entry, seconds):
    stamp = NOW - seconds
    for path in [entry, *entry.rglob("*")]:
        os.utime(path, (stamp, stamp), follow_symlinks=False)


def clone(fixture, name, marker=SEAL):
    """One generated entry, as a bot leaves it: a clone in a named temp folder."""
    entry = fixture / "tmp" / name
    entry.mkdir(parents=True)
    git(entry, "clone", "-q", "--no-local", str(fixture / "origins/source"), "repo")
    for rel in IGNORED:
        write(entry / "repo" / rel)
    if marker is not None:
        write(entry / ".synthetic-scratch", marker)
    age(entry, 2 * DAY)
    return entry


def size(entry):
    return sum(p.stat().st_size for p in entry.rglob("*")
               if p.is_file() and ".git" not in p.relative_to(entry).parts)


def run(root, op="apply", live=None, late=False, **fields):
    request = dict(BASE, op=op, **fields)
    request["recheck"] = dict(request) if live is None else dict(request, **live)
    write(root / "disk-fixture/request.json", json.dumps(request))
    host = Path(__file__).resolve() if late else SOURCE / "supervisor.py"
    proc = subprocess.run(
        [sys.executable, str(host), "--root", str(root), "--binary", BINARY, "--disk-git"],
        capture_output=True, text=True, timeout=50)
    assert proc.returncode == 0, "disk command failed"
    assert str(root) not in proc.stdout
    return json.loads(proc.stdout)


def causes(report):
    return {row["cause"]: row["count"] for row in report.get("blocked", [])}


def kept(root, entry, cause, **fields):
    before = sorted(str(p) for p in entry.rglob("*") if ".git" not in p.relative_to(entry).parts)
    report = run(root, **fields)
    assert report["freed_bytes"] == 0 and causes(report) == cause, (entry.name, causes(report), cause)
    after = sorted(str(p) for p in entry.rglob("*") if ".git" not in p.relative_to(entry).parts)
    assert before == after and (entry / "repo/.git/HEAD").is_file()
    return report


def removals(root):
    fixture = prep(root)
    # The daily pass takes an entry after a day, the low pass after four hours.
    entry = clone(fixture, "qa43720")
    expected = size(entry)
    plan = run(root, "plan", free_bytes=30 * GB)
    assert plan["mode"] == "daily" and plan["candidate_count"] == 1 and entry.is_dir()
    report = run(root, free_bytes=30 * GB)
    assert report["freed_bytes"] == expected and causes(report) == {}
    assert not entry.exists()
    entries = [clone(fixture, name) for name in ("tico-qa-1.abc", "qa-1.abc")]
    for entry in entries:
        age(entry, 5 * HOUR)
    expected = sum(size(entry) for entry in entries)
    assert run(root, free_bytes=30 * GB)["freed_bytes"] == 0
    report = run(root)
    assert report["mode"] == "low" and report["classes"][0]["count"] == 2
    assert report["freed_bytes"] == expected and not any(entry.exists() for entry in entries)
    assert run(root)["candidate_count"] == 0
    assert git(fixture / "origins/source", "status", "--porcelain") == ""
    assert (fixture / "home/.ssh/config").read_text() == "abc"
    print("old scratch clones went in the low and daily passes, their origin stayed")


def consent(root):
    fixture = prep(root)
    entry = clone(fixture, "qa-consent")
    marker = entry / ".synthetic-scratch"
    kept(root, entry, {"credential_name": 1}, scratch_clones=False)
    kept(root, entry, {"credential_name": 1}, scratch_clones="true")
    # Withdrawn between the plan and the removal.
    report = kept(root, entry, {"changed": 1}, live=dict(scratch_clones=False))
    assert report["candidate_count"] == 1
    # The line protocol has no Git evidence.
    proc = subprocess.run([BINARY, "--disk"], cwd=root, capture_output=True, text=True, timeout=12,
                          input=json.dumps(dict(BASE, op="apply", recheck=BASE)) + "\n")
    assert proc.returncode == 0 and causes(json.loads(proc.stdout)) == {"git_checkout": 1}
    marker.write_text("another marker")
    age(entry, 2 * DAY)
    kept(root, entry, {"credential_name": 1})
    marker.unlink()
    marker.symlink_to(write(root / "outside-marker", SEAL))
    age(entry, 2 * DAY)
    kept(root, entry, {"credential_name": 1})
    shutil.rmtree(entry)

    # Without a marker these names are never considered. The runner's own are
    # not considered with one either.
    for name, marker in [("tico-qa-2", None), ("tico-personal-old", SEAL), ("tico-git-trust-old", SEAL)]:
        entry = clone(fixture, name, marker)
        assert kept(root, entry, {})["candidate_count"] == 0
        shutil.rmtree(entry)
    # A marker says nothing about an entry that holds no clone.
    data = write(fixture / "tmp/tico-qa-empty/data")
    write(data.parent / ".synthetic-scratch", SEAL)
    age(data.parent, 2 * DAY)
    report = run(root)
    assert causes(report) == {"protected": 1} and data.read_text() == "abc"
    print("missing, changed or withdrawn consent and runner-owned names kept every entry")


def work(root):
    fixture = prep(root)

    def dirty(repo):
        (repo / "src/token.ts").write_text("new")

    def untracked(repo):
        write(repo / "src/notes.md")

    def hidden(repo):
        git(repo, "update-index", "--assume-unchanged", "src/token.ts")
        dirty(repo)

    def ignored(repo):
        write(repo / "private-output")

    def stash(repo):
        dirty(repo)
        git(repo, "stash", "push", "-q")

    def unpushed(repo):
        git(repo, "switch", "-qc", "other")
        dirty(repo)
        git(repo, "commit", "-qam", "private history")
        git(repo, "switch", "-q", "main")

    def lock(repo):
        (repo / ".git/index.lock").touch()

    def borrowed(repo):
        (repo / ".git/objects/info/alternates").touch()

    def elsewhere(repo):
        git(repo, "remote", "set-url", "origin", "../unverified")

    for change, cause in [(dirty, "unsaved_work"), (untracked, "unsaved_work"), (hidden, "unsaved_work"),
                          (ignored, "ignored_files"), (stash, "stash"), (unpushed, "unpushed"),
                          (lock, "locked"), (borrowed, "linked_worktree"), (elsewhere, "unpushed")]:
        entry = clone(fixture, "tico-qa-" + change.__name__)
        change(entry / "repo")
        age(entry, 2 * DAY)
        kept(root, entry, {cause: 1})
        shutil.rmtree(entry)
    print("edited, stashed, ignored, unpublished, locked and borrowing clones stayed")


def names(root):
    fixture = prep(root)
    for rel in ["notes-token.txt", "repo/node_modules/saved/auth.json", "repo/node_modules/saved/Cookies",
                "repo/node_modules/saved/id_ed25519", "repo/node_modules/saved/.env",
                "repo/node_modules/saved/server.key", "repo/node_modules/saved/api-token.txt",
                "repo/node_modules/saved/credentials", "repo/node_modules/saved/credentials.json",
                "repo/node_modules/saved/credentials/settings.json",
                "repo/node_modules/saved/credentials/local/notes"]:
        entry = clone(fixture, "tico-qa-name")
        extra = write(entry / rel)
        age(entry, 2 * DAY)
        kept(root, entry, {"credential_name": 1})
        assert extra.read_text() == "abc"
        shutil.rmtree(entry)

    # Tracked and published does not explain a key or sign-in file.
    origin = fixture / "origins/source"
    write(origin / "tests/server.key")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "key")
    entry = clone(fixture, "tico-qa-key")
    kept(root, entry, {"credential_name": 1})
    shutil.rmtree(entry)
    git(origin, "rm", "-q", "tests/server.key")
    git(origin, "commit", "-qm", "no key")

    # Links are never followed, wherever they lead.
    for target in (fixture / "home/.ssh", Path("missing")):
        entry = clone(fixture, "tico-qa-link")
        link = entry / "repo/node_modules/ssh"
        link.symlink_to(target)
        age(entry, 2 * DAY)
        kept(root, entry, {"live_file": 1})
        assert link.is_symlink()
        shutil.rmtree(entry)
    entry = clone(fixture, "tico-qa-hard")
    os.link(entry / "repo/node_modules/jose/dist/jwk/token.js", root / "second-name")
    kept(root, entry, {"credential_name": 1})
    shutil.rmtree(entry)
    assert (root / "second-name").read_text() == "abc"
    assert (fixture / "home/.ssh/config").read_text() == "abc"
    print("sign-ins, keys, loose data and links kept their scratch clones")


def activity(root):
    fixture = prep(root)
    entry = clone(fixture, "tico-qa-live")
    inside = "tmp/tico-qa-live/repo/src/token.ts"
    kept(root, entry, {"in_use": 1}, held=[inside])
    kept(root, entry, {"unknown_usage": 1}, held=None)
    kept(root, entry, {"protected": 1}, keep=[inside])
    kept(root, entry, {"mounted": 1}, mounts=["tmp/tico-qa-live/repo/node_modules"])
    # Opened, or no longer known, after the plan.
    for live, cause in [(dict(held=[inside]), "in_use"), (dict(held=None), "unknown_usage")]:
        assert kept(root, entry, {cause: 1}, live=live)["candidate_count"] == 1
    # Touched within the day, in the tree or only by Git.
    for rel in ("repo/node_modules/js-tokens/package.json", "repo/.git/logs/HEAD"):
        age(entry, 2 * DAY)
        os.utime(entry / rel, (NOW - HOUR, NOW - HOUR))
        kept(root, entry, {"recent": 1})
    age(entry, 2 * DAY)
    assert run(root)["freed_bytes"] > 0 and not entry.exists()
    print("open, mounted, retained and recently used clones stayed until idle")


def registrations(root):
    fixture = prep(root)
    outside = fixture / "workspace/elsewhere"

    def linked(name="tico-qa-tree", *options):
        entry = clone(fixture, name)
        git(entry / "repo", "worktree", "add", "-q", *(options or ("-b", "elsewhere")), str(outside))
        age(entry, 2 * DAY)
        return entry, entry / "repo/.git/worktrees/elsewhere"

    entry, registration = linked()
    pointer = registration / "gitdir"
    original = pointer.read_text()
    relative = "../../../../../../workspace/elsewhere/.git\n"
    assert (registration / relative.strip()).exists()

    def point(text):
        pointer.write_text(text)
        age(entry, 2 * DAY)

    for text in (original, relative):
        point(text)
        kept(root, entry, {"linked_worktree": 1})
        assert (outside / "src/token.ts").read_text() == "abc"
    # A folder without its .git file can still hold someone's edits.
    (outside / ".git").unlink()
    point(original)
    kept(root, entry, {"linked_worktree": 1})
    shutil.rmtree(outside)
    # These cannot show that the worktree is gone.
    for text in ("", "/nonexistent/elsewhere/.git\n", "../" * 40 + "elsewhere/.git\n",
                 original.replace("/.git", "/other")):
        point(text)
        kept(root, entry, {"linked_worktree": 1})
    pointer.unlink()
    age(entry, 2 * DAY)
    kept(root, entry, {"linked_worktree": 1})
    pointer.symlink_to(entry / "repo/src/token.ts")
    age(entry, 2 * DAY)
    kept(root, entry, {"linked_worktree": 1})
    pointer.unlink()
    point(original)
    # Git's lock marks a worktree on storage that is only detached.
    write(registration / "locked", "")
    age(entry, 2 * DAY)
    kept(root, entry, {"linked_worktree": 1})
    (registration / "locked").unlink()
    age(entry, 2 * DAY)
    expected = size(entry)
    assert run(root)["freed_bytes"] == expected and not entry.exists()

    # A deleted worktree's staged file and detached commit live on in the clone.
    for name, content in [("src/added.ts", "added"), ("src/token.ts", "staged")]:
        entry, _ = linked()
        write(outside / name, content)
        git(outside, "add", name)
        shutil.rmtree(outside)
        age(entry, 2 * DAY)
        kept(root, entry, {"unsaved_work": 1})
        assert git(entry / "repo", "rev-parse", "--verify", "worktrees/elsewhere/HEAD").strip()
        shutil.rmtree(entry)
    for args in (("rm", "-q", "src/token.ts"), ("update-index", "--chmod=+x", "src/token.ts")):
        entry, _ = linked()
        git(outside, *args)
        shutil.rmtree(outside)
        age(entry, 2 * DAY)
        kept(root, entry, {"unsaved_work": 1})
        shutil.rmtree(entry)
    entry, _ = linked("tico-qa-tree", "--detach")
    write(outside / "src/token.ts", "detached")
    git(outside, "commit", "-qam", "private history")
    shutil.rmtree(outside)
    age(entry, 2 * DAY)
    kept(root, entry, {"unpushed": 1})
    shutil.rmtree(entry)

    # The worktree returns after the second survey and before the removal.
    entry, _ = linked("tico-qa-late")
    shutil.rmtree(outside)
    age(entry, 2 * DAY)
    report = kept(root, entry, {"linked_worktree": 1}, late=True)
    assert report["candidate_count"] == 1 and (outside / ".git").is_file()
    shutil.rmtree(outside)
    assert run(root)["freed_bytes"] > 0 and not entry.exists()
    print("clones stayed for present, unclear or unsaved worktrees and went once those were gone")


for case in [removals, consent, work, names, activity, registrations]:
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        case(Path(directory))
