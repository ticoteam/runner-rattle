"""Development process I/O, local Git, digest and fixed SQLite operations."""
import argparse
import base64
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import select
import struct
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time
import sqlite_bridge

REAPER = Path(__file__).resolve().with_name(".fixture-reaper")
REAPER_SIGNALS = {signal.SIGCHLD, signal.SIGINT, signal.SIGTERM, signal.SIGUSR1, signal.SIGUSR2}

PROVIDERS = {"pi", "codex", "claude", "antigravity", "job", "sidejob",
             "watcher", "mcp", "browser", "screen", "search", "tool", "login", "rewrite", "agy_usage"}
CLONE_DIRS = {".rattle-personal", ".rattle-fetch"}
GIT = {"status", "rev-parse", "worktree", "check-ref-format",
       "symbolic-ref", "ls-files", "rev-list"}
STANDING = ("AGENTS.md", "AGENT.md", "CLAUDE.md", "state.md", "memory/archive/state.md")
STANDING_COMMIT = ["commit", "-q", "--only", "-m", "Instructions: AGENTS.md with Tico's standing section", "--"]
INSTRUCTION_READS = (
    ["ls-files", "--stage", "-z", "--", "AGENTS.md", "CLAUDE.md"],
    ["cat-file", "blob", "HEAD:AGENTS.md"],
    ["cat-file", "blob", "HEAD:CLAUDE.md"],
    ["diff", "--cached", "--quiet", "--", "AGENTS.md", "CLAUDE.md"],
)


def below(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError("outside temporary root")
    return path


def clone_target(root, cwd, req):
    """Both paths must still name the runner's freshly opened directories."""
    name = cwd / req["args"][5]
    dest = below(root, name)
    if (not re.fullmatch(r"\.rattle-fetch/stage-[0-9]+/repo", dest.relative_to(root).as_posix())
            or Path(os.path.abspath(name)) != dest or not dest.is_dir()):
        raise ValueError("invalid temporary checkout")
    parent, child = dest.parent.lstat(), dest.lstat()
    if (req.get("clone_identity") != [parent.st_dev, parent.st_ino, child.st_dev, child.st_ino]
            or any(dest.iterdir())):
        raise ValueError("temporary checkout changed")


def disk_blobs(root, cwd, args):
    """Allow only read-only, unfiltered object IDs inside a sealed disposable checkout."""
    if args[:3] != ["hash-object", "--no-filters", "--"] or not 4 <= len(args) <= 67:
        return False
    base = root / "disk-fixture"
    if not any(cwd.is_relative_to(base / part) for part in ("workspace", "tmp")):
        return False
    marker = base / ".synthetic"
    if (marker.is_symlink() or not marker.is_file() or marker.stat().st_nlink != 1 or
            marker.stat().st_size > 64 or marker.read_bytes() != b"disposable-disk-fixture-v1" or
            not (cwd / ".git").is_dir() or (cwd / ".git").is_symlink()):
        return False
    return regular_blobs(cwd, args)


def regular_blobs(cwd, args):
    if args[:3] != ["hash-object", "--no-filters", "--"] or not 4 <= len(args) <= 67:
        return False
    total = 0
    for name in args[3:]:
        if (not isinstance(name, str) or len(name) > 1024 or "\\" in name or
                any(part in ("", ".", "..", ".git") for part in name.split("/"))):
            return False
        path = cwd / name
        if below(cwd, name) != path or not path.is_file():
            return False
        stat = path.stat()
        total += stat.st_size
        if stat.st_uid != os.getuid() or stat.st_nlink != 1 or stat.st_size > 1 << 20 or total > 8 << 20:
            return False
    return True


def registered_task(root, cwd, args, record):
    """Restrict two operations to the named disposable worktree registration."""
    projects = root / "projects"
    registry = projects / ".rattle-worktrees"
    if not isinstance(record, str):
        return False
    marker = root / record
    if (marker.parent != registry or marker.suffix != ".json" or below(root, marker) != marker or
            not marker.is_file() or marker.stat().st_nlink != 1 or marker.stat().st_size > 65536):
        return False
    data = json.loads(marker.read_text())
    if not isinstance(data, dict) or not isinstance(data.get("path"), str):
        return False
    original = projects / data["path"]
    if (not original.is_relative_to(projects) or original == projects or below(projects, original) != original or
            original.is_relative_to(registry) or original.is_relative_to(projects / "repos")):
        return False
    allowed = [original]
    slot = data.get("release_slot")
    if slot:
        if not isinstance(slot, str) or not re.fullmatch(r"[A-Za-z0-9._~-]{1,40}-[0-9]{8}T[0-9]{6}Z(?:-[2-9])?", slot):
            return False
        parked = original.parent / ".left-behind" / slot / "checkout"
        if below(projects, parked) != parked:
            return False
        allowed.append(parked)
    moving = args[:3] == ["worktree", "move", "--"]
    if moving:
        if len(args) != 5 or len(allowed) != 2:
            return False
        source, destination = [below(projects, cwd / arg) for arg in args[3:]]
        if ({source, destination} != set(allowed) or destination.exists() or destination.is_symlink() or
                not destination.parent.is_dir()):
            return False
    else:
        source = cwd
        if source not in allowed or not regular_blobs(source, args):
            return False
    pointer = source / ".git"
    if (not pointer.is_file() or pointer.is_symlink() or pointer.stat().st_nlink != 1 or
            pointer.stat().st_size > 4096):
        return False
    line = pointer.read_text().strip()
    if not line.startswith("gitdir: "):
        return False
    admin = Path(line[8:])
    if not admin.is_absolute() or below(projects, admin) != admin or admin.parent.name != "worktrees":
        return False
    common = admin.parent.parent
    backlink = admin / "gitdir"
    if (common.name != ".git" or (moving and common.parent != cwd) or backlink.is_symlink() or
            not backlink.is_file() or backlink.stat().st_size > 4096 or backlink.read_text().strip() != str(pointer)):
        return False
    info = common.stat()
    return data.get("expected_base") == f"{info.st_dev}-{info.st_ino}"


def git_capture(proc, cancelled, timeout=30, cap=256 << 20, err_cap=1 << 20):
    """Drain both pipes of an owned session leader. Never return partial stdout."""
    out, err = bytearray(), bytearray()
    deadline = time.monotonic() + timeout
    excess = False
    try:
        with proc.stdout, proc.stderr, selectors.DefaultSelector() as pipes:
            pipes.register(proc.stdout, selectors.EVENT_READ, (out, cap))
            pipes.register(proc.stderr, selectors.EVENT_READ, (err, err_cap))
            while True:
                if cancelled():
                    raise InterruptedError("fixture stopped")
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired("git", timeout)
                # Do not reap the leader until every pipe closes. Its pid
                # remains reserved if a helper keeps the session open.
                if not pipes.get_map():
                    try:
                        proc.wait(timeout=.01)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                for key, _ in pipes.select(.05):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        pipes.unregister(key.fd)
                        continue
                    target, limit = key.data
                    room = limit - len(target)
                    excess |= target is out and len(chunk) > room
                    target.extend(chunk[:room])
        if excess:
            raise ValueError("git output too large")
        return proc.returncode, bytes(out), bytes(err)
    finally:
        # Only Popen handles launched as our own session leaders reach here.
        # Keep the unreaped pid reserved throughout escalation.
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                time.sleep(.3 if cancelled() else 2)
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()


def initial_copy(root, cwd, args):
    """Receive one exact local revision in a generated bare repository."""
    if len(args) != 8 or args[:6] != ["fetch", "-q", "--no-tags", "--no-write-fetch-head",
                                     "--no-recurse-submodules", "--"]:
        return False
    return sealed_pair(root, cwd, args[6], args[7])


def sealed_pair(root, cwd, source_arg, refspec=None):
    location = re.fullmatch(r"projects/\.rattle-published/bot-([a-z][a-z0-9_-]{0,49})",
                            cwd.relative_to(root).as_posix())
    if not location or source_arg != "../../bot-" + location[1]:
        return False
    bot = location[1]
    source = root / "projects" / ("bot-" + bot)
    admin = source / ".git"

    def read(path):
        if (below(root, path) != path or not path.is_file() or path.stat().st_uid != os.getuid() or
                path.stat().st_nlink != 1 or path.stat().st_size > 65536):
            raise ValueError("invalid publication fixture")
        return path.read_text()

    config = json.loads(read(root / "runner.json"))
    if refspec is None and (config.get("synthetic_note_merge") is not True or config.get("synthetic_note_commits") is not True):
        return False
    if (any(config.get(k) is not True for k in ("synthetic_session_checkouts", "synthetic_session_waits",
                                               "synthetic_initial_publication")) or
            config.get("projects_dir") != "projects" or
            config.get("repos", {}).get(bot) != source.relative_to(root).as_posix() or
            below(root, admin) != admin or not admin.is_dir()):
        return False
    runner = config.get("runner_id", "")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,49}", runner):
        return False
    def identity(path):
        st = path.stat()
        return f"{st.st_dev}-{st.st_ino}"
    permit = dict(runner=runner, bot=bot, admin=identity(admin), destination=identity(cwd))
    for folder in (admin, cwd):
        default = ["[core]", "repositoryformatversion = 0", "filemode = true"]
        default += ["bare = true"] if folder == cwd else ["bare = false", "logallrefupdates = true"]
        if ([s.strip().lower() for s in read(folder / "config").splitlines()] != default or
                json.loads(read(folder / "rattle-publish")) != permit or
                read(folder / "HEAD").strip() != "ref: refs/heads/main" or
                below(root, folder / "hooks") != folder / "hooks" or
                any(p.is_symlink() or not p.name.endswith(".sample") for p in (folder / "hooks").iterdir())):
            return False
        for name in ("config.worktree", "objects/info/alternates", "objects/info/http-alternates",
                     "refs/replace", "shallow", "index.lock"):
            if os.path.lexists(folder / name):
                return False
        for name in ("objects", "objects/pack", "refs", "refs/heads", "refs/heads/main", "packed-refs"):
            if below(root, folder / name) != folder / name:
                return False
    head = read(admin / "refs/heads/main").strip()
    return bool(re.fullmatch("[0-9a-f]{40}", head) and (refspec is None or refspec == head + ":refs/heads/main"))


def merge_operation(root, cwd, args, req):
    """Only object operations on a registered task with a locally approved draft."""
    name = req.get("merge_draft")
    if (not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9._-]{0,79}", name)
            or not registered_task(root, cwd, ["hash-object", "--no-filters", "--", name],
                                   req.get("worktree_marker"))):
        return False
    config = root / "runner.json"
    if config.is_symlink() or not config.is_file() or config.stat().st_size > 1 << 20:
        return False
    links = json.loads(config.read_text()).get("synthetic_worktree_links", {})
    if not isinstance(links, dict) or not any(
            link.get("path") == cwd.relative_to(root / "projects").as_posix() and
            link["merge_draft"].get("file") == name for link in links.values()
            if isinstance(link, dict) and isinstance(link.get("merge_draft"), dict)):
        return False
    if "input" in req:
        return args == ["mktree", "-z"]
    if args in (["merge-tree", "--write-tree", "HEAD", "origin/main"],
                ["hash-object", "-w", "--no-filters", "--", name]):
        return True
    oid = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
    if args[:2] == ["ls-tree", "-z"] and len(args) == 3:
        return re.fullmatch(oid, args[2])
    return (len(args) == 6 and args[0] == "commit-tree" and args[2] == "-p"
            and args[4:] == ["-m", "Save unrelated task edit"]
            and all(re.fullmatch(oid, args[i]) for i in (1, 3)))


def note_operation(root, cwd, args):
    """Object I/O and fast-forward in the same opted-in, sealed publication pair."""
    bot = cwd.name.removeprefix("bot-")
    dest = root / "projects/.rattle-published" / cwd.name
    prefix = ["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", "--"]
    if (cwd != root / "projects" / ("bot-" + bot) or
            not sealed_pair(root, dest, "../../bot-" + bot)):
        return False
    admin = cwd / ".git"
    if any(os.path.lexists(admin / item) for item in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-apply",
            "rebase-merge", "REVERT_HEAD", "info/attributes", "info/grafts", "refs/replace")):
        return False
    oid = r"[0-9a-f]{40}"
    if args[:-1] == [*prefix, "../.rattle-published/" + cwd.name]:
        return (re.fullmatch(oid, args[-1]) and
                (dest / "refs/heads/main").read_text().strip() == args[-1])
    if args in (["hash-object", "-w", "--stdin"], ["mktree", "-z"]):
        return True
    if args[:2] == ["ls-tree", "-z"] and len(args) == 3:
        return re.fullmatch(oid + r"(:memory)?", args[2])
    if args[:-1] in (["cat-file", "blob"], ["merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore"]):
        return re.fullmatch(oid, args[-1])
    return (len(args) == 8 and args[0] == "commit-tree" and args[2] == args[4] == "-p"
            and args[6:] == ["-m", "Keep both additions to learnings"]
            and all(re.fullmatch(oid, args[i]) for i in (1, 3, 5)))


ALIAS_PROBE = ["ls-files", "--stage", "--", "AGENTS.md", "CLAUDE.md"]


def marked_git(root, cwd, args):
    """Bind write arguments to one opted-in generated repository and its registration."""
    standing = (args == ALIAS_PROBE or args == ["ls-tree", "--name-only", "HEAD", "--", *STANDING] or
                args == ["diff", "--cached", "--quiet", "HEAD", "--", *STANDING] or
                args in (["cat-file", "-p", "HEAD:" + name] for name in STANDING) or
                args[:6] == STANDING_COMMIT or args[:3] == ["add", "--", "AGENTS.md"])
    catchup = args[:1] in (["diff-tree"], ["diff-index"], ["restore"]) or args[:2] == ["cat-file", "-s"]
    archive = args == ["stash", "create"] or (len(args) == 4 and args[0] == "update-ref" and
                                               args[1].startswith("refs/rattle/session-wip/"))
    if catchup or archive or standing:
        scope = []
    elif args[:3] == ["add", "-N", "--"]:
        scope = args[3:]
    elif (args[:4] == ["commit", "-q", "--only", "-m"] and len(args) >= 7 and args[5] == "--" and
          re.fullmatch(r"Memory from run ([a-z][a-z0-9_-]{0,49})\n\nTico-Run: \1", args[4])):
        scope = args[6:]
    else:
        return False
    if not catchup and not archive and not standing and scope not in (["memory"], ["knowledge"], ["memory", "knowledge"]):
        return False
    location = re.fullmatch(r"projects/(sessions/)?bot-([a-z][a-z0-9_-]{0,49})(?:/([a-z][a-z0-9_-]{0,49}))?",
                            cwd.relative_to(root).as_posix())
    if not location or bool(location[1]) != bool(location[3]):
        return False
    bot, task = location[2], location[3]
    base = root / "projects" / ("bot-" + bot)
    common = base / ".git"

    def text(path):
        if (below(root, path) != path or not path.is_file() or path.stat().st_nlink != 1 or
                path.stat().st_uid != os.getuid() or path.stat().st_size > 65536):
            raise ValueError("unverified note fixture")
        return path.read_text()

    config = json.loads(text(root / "runner.json"))
    runner = config.get("runner_id", "")
    option = "synthetic_branch_catchup" if catchup else "synthetic_note_commits"
    if archive:
        option = "synthetic_session_archives"
    if standing:
        option = "synthetic_standing"
    if (not re.fullmatch(r"[a-z][a-z0-9_-]{0,49}", runner) or config.get(option) is not True or
            config.get("synthetic_session_checkouts") is not True or config.get("projects_dir") != "projects" or
            config.get("repos", {}).get(bot) != base.relative_to(root).as_posix() or
            below(root, common) != common or not common.is_dir()):
        return False
    inode = f"{common.stat().st_dev}-{common.stat().st_ino}"
    marker = "rattle-standing" if standing else "rattle-notes"
    if not catchup and not archive and json.loads(text(common / marker)) != dict(
            runner=runner, bot=bot, admin=inode):
        return False
    # The generated fixture starts with just the four Git init defaults.
    lines = [s.strip().lower() for s in text(common / "config").splitlines()]
    if lines != ["[core]", "repositoryformatversion = 0", "filemode = true", "bare = false", "logallrefupdates = true"]:
        return False
    if below(root, common / "hooks") != common / "hooks" or any(
            item.is_symlink() or not item.name.endswith(".sample") for item in (common / "hooks").iterdir()):
        return False
    admin = common
    if task:
        admin = Path(text(cwd / ".git").strip().removeprefix("gitdir: "))
        if (admin.parent != common / "worktrees" or below(root, admin) != admin or
                text(admin / "commondir").strip() != "../.." or text(admin / "gitdir").strip() != str(cwd / ".git")):
            return False
        record = root / f"projects/.rattle-worktrees/{len(task)}-{task}-{len(bot)}-{bot}.json"
        row = json.loads(text(record))
        if (row.get("task_id") != task or row.get("repo") != bot or row.get("expected_base") != inode or
                row.get("path") != f"sessions/bot-{bot}/{task}" or row.get("checkout_state") != "ready"):
            return False
    branch = f"rattle-session/{bot}/{task}" if task else "main"
    if text(admin / "HEAD").strip() != "ref: refs/heads/" + branch:
        return False
    refused = [common / "info/attributes", cwd / ".gitattributes", common / "config.worktree",
               admin / "config.worktree", admin / "MERGE_HEAD", admin / "CHERRY_PICK_HEAD",
               admin / "REVERT_HEAD", admin / "rebase-merge", admin / "rebase-apply"]
    if any(p.exists() or p.is_symlink() for p in refused):
        return False
    if standing:
        if (task or os.path.lexists(admin / "index.lock") or below(root, admin / "index") != admin / "index" or
                not (admin / "index").is_file() or (admin / "index").stat().st_nlink != 1 or
                any(os.path.lexists(cwd / path / ".gitattributes") for path in ("memory", "memory/archive"))):
            return False
        for name in STANDING:
            path = cwd / name
            if args == ALIAS_PROBE and name in ("AGENTS.md", "CLAUDE.md") and path.is_symlink():
                info = path.lstat()
                if os.readlink(path) != "AGENT.md" or info.st_uid != os.getuid() or info.st_nlink != 1:
                    return False
                continue
            if below(root, path) != path or (os.path.lexists(path) and (
                    not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 1048576)):
                return False
        if args[0] in ("add", "commit"):
            names = args[2:] if args[0] == "add" else args[6:]
            return (names[:1] == ["AGENTS.md"] and names == [n for n in STANDING if n in names]
                    and (cwd / "AGENTS.md").is_file())
        return True
    if archive:
        policy = config.get("synthetic_session_departures", {})
        if (not task or row.get("branch") != branch or row.get("link_id") != f"session-{bot}-{task}" or
                row.get("setup_pending") is not False or config.get("closed_tasks", {}).get(task) is not True or
                policy.get("apply") is not True or not policy.get("low_space") or
                any(os.path.lexists(admin / name) for name in ("locked", "index.lock", "sequencer", "BISECT_START")) or
                below(root, admin / "index") != admin / "index" or not (admin / "index").is_file() or
                (admin / "index").stat().st_nlink != 1):
            return False
        permit = json.loads(text(common / "rattle-archive"))
        current = text(common / "refs/heads" / branch).strip()
        if (not re.fullmatch("[0-9a-f]{40}", current) or permit.get("runner") != runner or
                permit.get("bot") != bot or permit.get("admin") != inode or
                permit.get("tasks", {}).get(task) != current):
            return False
        names = []
        for child in cwd.iterdir():
            if child.name == ".git":
                continue
            if len(names) >= 16 or not re.fullmatch(r"[a-z][a-z0-9._-]{0,79}", child.name):
                return False
            names.append(child.name)
        if not regular_blobs(cwd, ["hash-object", "--no-filters", "--", *names]):
            return False
        ref = f"refs/rattle/session-wip/{runner}/{bot}/{task}"
        if below(root, common / ref) != common / ref or os.path.lexists(common / ref):
            return False
        return args == ["stash", "create"] or (
            args[:2] == ["update-ref", ref] and re.fullmatch("[0-9a-f]{40}", args[2]) and
            int(args[2], 16) != 0 and args[3] == "0" * 40)
    if catchup:
        if not task or row.get("branch") != branch or row.get("link_id") != f"session-{bot}-{task}":
            return False
        permit = json.loads(text(common / "rattle-catchup"))
        old, tip = permit.get("before"), permit.get("after")
        subtree = permit.get("subtree")
        if (not all(isinstance(h, str) and re.fullmatch("[0-9a-f]{40}", h) for h in (old, tip)) or
                not isinstance(subtree, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,49}", subtree) or
                permit != dict(runner=runner, bot=bot, admin=inode, before=old, after=tip, subtree=subtree) or
                row.get("expected_head") != old or old == tip or
                text(common / "refs/heads" / branch).strip() != tip or
                os.path.lexists(cwd / subtree) or os.path.lexists(admin / "index.lock") or
                below(root, admin / "index") != admin / "index" or not (admin / "index").is_file() or
                (admin / "index").stat().st_nlink != 1):
            return False
        if args in (
            ["diff-tree", "-r", "--no-renames", "--raw", "--no-abbrev", "-z", old, tip, "--"],
            ["diff-index", "--cached", "--quiet", old, "--"],
        ):
            return True
        file = args[-1].removeprefix(tip + ":")
        if not re.fullmatch(subtree + "/[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", file):
            return False
        return args in (["cat-file", "-s", tip + ":" + file],
                        ["restore", "--source=" + tip, "--staged", "--worktree", "--", file])
    return all((cwd / name).is_dir() and below(root, cwd / name) == cwd / name for name in scope)


def fixture_git(root, cwd, args):
    """Allow only the source -> bare mirror -> base links in this fixture."""
    if not args:
        return False
    parts = cwd.relative_to(root).parts
    if len(parts) != 3 or parts[0] != "repository-fixture":
        return False
    _, role, name = parts
    if role not in ("sources", "mirrors", "bases") or not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
        return False
    if role == "sources" and re.fullmatch(r"catalog-[a-zA-Z0-9_][a-zA-Z0-9._-]*", name):
        if args == ["init", "-q", "-b", "main"]:
            return not any(cwd.iterdir())
        if args == ["diff", "--cached", "--quiet", "--"]:
            return True
        for prefix in (["add", "--"], ["commit", "-qm", "Refresh synthetic catalog", "--only", "--"]):
            if args[:len(prefix)] == prefix:
                paths = args[len(prefix):]
                return 1 <= len(paths) <= 500 and all(
                    re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,119}", path) and
                    below(root, cwd / path) == cwd / path for path in paths)
    if args in INSTRUCTION_READS:
        return role == "bases"
    if args[:3] == ["hash-object", "--no-filters", "--"] and role == "bases":
        marker = cwd / ".git/tico-managed"
        if (below(cwd, marker) != marker or not marker.is_file() or marker.stat().st_nlink != 1 or
                marker.stat().st_size > 4096):
            return False
        data = json.loads(marker.read_text())
        return (isinstance(data, dict) and isinstance(data.get("name"), str) and
                data["name"].replace("/", "__") == name and regular_blobs(cwd, args))
    if args == ["remote", "get-url", "origin"]:
        return role in ("sources", "mirrors", "bases")
    if args == ["for-each-ref", "--format=%(refname)"]:
        return role == "bases"
    if args == ["merge", "--ff-only", "--no-edit", "refs/rattle/fetched"]:
        return role == "bases"
    if args[:-1] == ["clone", "-q", "--mirror", "--no-local", "--", "."] and role == "sources":
        target, pos = "mirrors", -1
    elif args[:-1] == ["clone", "-q", "--no-local", "--", "."] and role == "mirrors":
        target, pos = "bases", -1
    elif len(args) == 7 and args[:5] == ["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--"]:
        if role == "mirrors" and args[-1] == "refs/heads/main:refs/heads/main":
            target, pos = "sources", 5
        elif role == "bases" and args[-1] == "refs/heads/main:refs/rattle/fetched":
            target, pos = "mirrors", 5
        else:
            return False
    else:
        return False
    key = args[pos].split("/")[-1]
    if key in (".", "..") or not re.fullmatch(r"[a-zA-Z0-9._-]+", key):
        raise ValueError("invalid fixture key")
    expected = root / "repository-fixture" / target / key
    if (args[pos] != f"../../{target}/{key}" or below(root, cwd / args[pos]) != expected
            or (target != "sources" and role != "sources" and key != name)):
        raise ValueError("unexpected local repository link")
    args[pos] = str(expected)
    return True


def send(stream, value):
    stream.write(json.dumps(value, separators=(",", ":")) + "\n")
    stream.flush()


def stop(proc):
    try:
        proc.terminate()
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        if getattr(proc, "subreaper", False):
            proc.send_signal(signal.SIGUSR2)
            try:
                proc.wait(timeout=2)
                return
            except subprocess.TimeoutExpired:
                pass
        proc.kill()
        proc.wait(timeout=2)


class StatusOpenFailed(OSError):
    """The per-process record could not be created before launch."""


def launch(root, cwd, script, args, env, record, scope_pid=False):
    # Keep children of separate attempts in separate subreaper trees. The
    # temporary signal mask belongs only to this thread across spawn.
    status = -1
    if record:
        try:
            status = os.open(record,
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise StatusOpenFailed() from exc
    read, notify = os.pipe() if script.name == "job.py" or scope_pid else (-1, -1)
    managed = record and record != root / "fixture-reap.status"
    control, offer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC) if managed else (-1, -1)
    old = signal.pthread_sigmask(signal.SIG_BLOCK, REAPER_SIGNALS)
    try:
        proc = subprocess.Popen(
            [REAPER, str(os.getpid()), str(status), str(notify), str(control), sys.executable, "-I",
             str(script), *args], cwd=cwd,
            pass_fds=tuple(fd for fd in (status, notify, control) if fd >= 0), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, bufsize=0)
        proc.subreaper = True
        proc.can_keep = bool(record)
        try:
            proc.pidfd = os.pidfd_open(proc.pid, getattr(os, "PIDFD_NONBLOCK", 0))
        except (AttributeError, OSError):
            proc.pidfd = -1
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            os.set_blocking(stream.fileno(), False)
        if notify >= 0:
            os.close(notify)
            notify = -1
            # Background RSS samples and generated scope receipts refer
            # to the child itself, not the per-child reaper.
            if not select.select([read], [], [], 2)[0] or not (pid := os.read(read, 32)):
                if proc.pidfd >= 0:
                    os.close(proc.pidfd)
                    proc.pidfd = -1
                stop(proc)
                raise ValueError("child failed to start")
            proc.worker_pid = int(pid)
        proc.selection = os.fdopen(offer, "wb", buffering=0) if managed else None
        offer = -1
        return proc
    finally:
        for fd in (status, notify, read, control, offer):
            if fd >= 0:
                os.close(fd)
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


def quiet_claude(proc):
    """Inspect only the generated worker and the reaper that launched it."""
    if not getattr(proc, "fixture_claude", False) or proc.returncode is not None:
        return False
    owner, worker = str(proc.pid), str(proc.worker_pid)
    parent = Path("/proc") / owner / "task" / owner / "children"
    task = Path("/proc") / worker

    def owns_worker():
        with parent.open("rb") as source:
            names = source.read(64)
        return proc.returncode is None and len(names) < 64 and names.split() == [worker.encode("ascii")]

    try:
        if not owns_worker():
            return False
        # A thread can have children of its own. Decline reuse if the
        # generated worker has more than one thread or is going away.
        with (task / "status").open("rb") as source:
            status = source.read(4096)
            if b"Threads:\t1\n" not in status or b"State:\tZ" in status:
                return False
        with (task / "task" / worker / "children").open("rb") as source:
            if source.read(1):
                return False
        return owns_worker()
    except OSError:
        return False


LINE_LIMIT = 64 * 1024 * 1024
STDERR_LIMIT = 131072
STDIN_QUEUE_LIMIT = 64


class ChildStream:
    """Event-driven nonblocking pipes and exit tracking for one fixture child."""
    __slots__ = (
        "key", "proc", "observe_eof", "stdin_stream", "stdout_stream", "stderr_stream",
        "stdin_fd", "stdout_fd", "stderr_fd", "pidfd", "stdin_queue", "stdin_buf",
        "stdin_off", "stdin_registered", "closed", "exited", "reap_reported",
        "reap_retry_at", "out_buf", "out_failed", "err_tail", "err_truncated",
    )

    def __init__(self, key, proc, observe_eof, selector):
        self.key = key
        self.proc = proc
        self.observe_eof = observe_eof
        self.stdin_stream = proc.stdin
        self.stdout_stream = proc.stdout
        self.stderr_stream = proc.stderr
        self.stdin_fd = proc.stdin.fileno()
        self.stdout_fd = proc.stdout.fileno()
        self.stderr_fd = proc.stderr.fileno()
        self.pidfd = getattr(proc, "pidfd", -1)
        self.stdin_queue = deque()
        self.stdin_buf = None
        self.stdin_off = 0
        self.stdin_registered = False
        self.closed = False
        self.exited = False
        self.reap_reported = False
        self.reap_retry_at = 0.0
        self.out_buf = bytearray()
        self.out_failed = False
        self.err_tail = bytearray()
        self.err_truncated = False
        selector.register(self.stdout_fd, selectors.EVENT_READ, ("stdout", self))
        selector.register(self.stderr_fd, selectors.EVENT_READ, ("stderr", self))
        if self.pidfd >= 0:
            selector.register(self.pidfd, selectors.EVENT_READ, ("pidfd", self))

    def _unregister(self, selector, fd):
        if fd >= 0:
            try:
                selector.unregister(fd)
            except (KeyError, ValueError):
                pass

    def close_stdin(self, selector):
        if self.stdin_registered:
            self._unregister(selector, self.stdin_fd)
            self.stdin_registered = False
        self.stdin_buf = None
        self.stdin_off = 0
        self.stdin_queue.clear()
        self.closed = True
        if self.stdin_fd >= 0:
            self.stdin_fd = -1
            try:
                self.stdin_stream.close()
            except OSError:
                pass

    def close_stdout(self, selector):
        if self.stdout_fd >= 0:
            self._unregister(selector, self.stdout_fd)
            self.stdout_fd = -1
            try:
                self.stdout_stream.close()
            except OSError:
                pass

    def close_stderr(self, selector):
        if self.stderr_fd >= 0:
            self._unregister(selector, self.stderr_fd)
            self.stderr_fd = -1
            try:
                self.stderr_stream.close()
            except OSError:
                pass

    def close_pidfd(self, selector):
        if self.pidfd >= 0:
            self._unregister(selector, self.pidfd)
            fd = self.pidfd
            self.pidfd = -1
            self.proc.pidfd = -1
            try:
                os.close(fd)
            except OSError:
                pass

    def close_all(self, selector):
        self.close_stdin(selector)
        self.close_stdout(selector)
        self.close_stderr(selector)
        self.close_pidfd(selector)

    def offer(self, frame, selector):
        if self.closed:
            if frame is None:
                return
            raise BrokenPipeError()
        if len(self.stdin_queue) >= STDIN_QUEUE_LIMIT:
            raise BlockingIOError("fixture stopped reading")
        if frame is None:
            payload = None
        elif isinstance(frame, tuple):
            payload = (frame[0] + "\n").encode("utf-8")
        else:
            payload = (json.dumps(frame, separators=(",", ":")) + "\n").encode("utf-8")
        self.stdin_queue.append(payload)
        self.flush_stdin(selector)

    def flush_stdin(self, selector):
        while not self.closed:
            if self.stdin_buf is None:
                if not self.stdin_queue:
                    if self.stdin_registered:
                        self._unregister(selector, self.stdin_fd)
                        self.stdin_registered = False
                    return
                nxt = self.stdin_queue.popleft()
                if nxt is None:
                    self.close_stdin(selector)
                    return
                self.stdin_buf = nxt
                self.stdin_off = 0
            try:
                written = os.write(self.stdin_fd, memoryview(self.stdin_buf)[self.stdin_off:])
            except BlockingIOError:
                if not self.stdin_registered:
                    selector.register(self.stdin_fd, selectors.EVENT_WRITE, ("stdin", self))
                    self.stdin_registered = True
                return
            except OSError:
                self.close_stdin(selector)
                return
            if written <= 0:
                self.close_stdin(selector)
                return
            self.stdin_off += written
            if self.stdin_off >= len(self.stdin_buf):
                self.stdin_buf = None
                self.stdin_off = 0

    def _emit_line(self, raw_bytes, events_out):
        line = raw_bytes.removesuffix(b"\r").decode("utf8")
        events_out.append(dict(op="in", id=self.key, line=line))

    def read_stdout(self, selector, events_out, max_bytes=262144):
        if self.stdout_fd < 0 or self.out_failed:
            return
        total = 0
        pending = self.out_buf
        while total < max_bytes:
            try:
                chunk = os.read(self.stdout_fd, 65536)
            except BlockingIOError:
                return
            except OSError:
                chunk = b""
            if not chunk:
                if pending:
                    try:
                        self._emit_line(pending, events_out)
                    except UnicodeDecodeError:
                        self.out_failed = True
                        try:
                            self.proc.send_signal(signal.SIGUSR2)
                        except ProcessLookupError:
                            pass
                    pending.clear()
                self.close_stdout(selector)
                if self.observe_eof and not self.exited and not self.out_failed and self.proc.poll() is None:
                    events_out.append(dict(op="eof", id=self.key))
                return
            total += len(chunk)
            try:
                if b"\n" not in chunk:
                    if len(pending) + len(chunk) > LINE_LIMIT:
                        raise ValueError("provider line exceeds limit")
                    pending.extend(chunk)
                    continue
                parts = chunk.split(b"\n")
                first = parts[0]
                if len(pending) + len(first) > LINE_LIMIT:
                    raise ValueError("provider line exceeds limit")
                if pending:
                    pending.extend(first)
                    self._emit_line(pending, events_out)
                    pending.clear()
                else:
                    self._emit_line(first, events_out)
                for middle in parts[1:-1]:
                    if len(middle) > LINE_LIMIT:
                        raise ValueError("provider line exceeds limit")
                    self._emit_line(middle, events_out)
                tail = parts[-1]
                if tail:
                    if len(tail) > LINE_LIMIT:
                        raise ValueError("provider line exceeds limit")
                    pending.extend(tail)
            except ValueError:
                pending.clear()
                self.out_failed = True
                self.close_stdout(selector)
                try:
                    self.proc.send_signal(signal.SIGUSR2)
                except ProcessLookupError:
                    pass
                return

    def read_stderr(self, selector, max_bytes=262144):
        if self.stderr_fd < 0:
            return
        total = 0
        while total < max_bytes:
            try:
                chunk = os.read(self.stderr_fd, 65536)
            except BlockingIOError:
                return
            except OSError:
                chunk = b""
            if not chunk:
                self.close_stderr(selector)
                return
            total += len(chunk)
            self.err_tail.extend(chunk)
            if len(self.err_tail) > STDERR_LIMIT:
                self.err_truncated = True
                del self.err_tail[:-STDERR_LIMIT]

    def try_reap(self, selector, events_out):
        if self.exited:
            return True
        if self.reap_retry_at > time.monotonic():
            return False
        self.reap_retry_at = 0.0
        try:
            code = self.proc.poll()
        except OSError:
            # A readable pidfd stays readable. Fall back to timed polling
            # while retaining ownership of the process and its pipes.
            self.close_pidfd(selector)
            if not self.reap_reported:
                events_out.append(dict(op="reap_failed", id=self.key))
                self.reap_reported = True
            self.reap_retry_at = time.monotonic() + 0.25
            return False
        if code is None:
            return False
        self.exited = True
        self.close_pidfd(selector)
        self.close_stdin(selector)
        # Drain all buffered bytes without waiting for an inherited pipe writer.
        self.read_stdout(selector, events_out, max_bytes=1 << 30)
        if self.stdout_fd >= 0:
            if self.out_buf and not self.out_failed:
                try:
                    self._emit_line(self.out_buf, events_out)
                except UnicodeDecodeError:
                    pass
                self.out_buf.clear()
            self.close_stdout(selector)
        self.read_stderr(selector, max_bytes=1 << 30)
        self.close_stderr(selector)
        tail = bytes(self.err_tail)
        if self.err_truncated:
            # Never forward a partial first line after truncation.
            tail = tail.partition(b"\n")[2]
        events_out.append(dict(op="exit", id=self.key, code=code, stderr=tail.decode("utf8", "replace")))
        return True


def records(chunks, limit=64*1024*1024):
    """Decode complete fixture records only. Bound even a missing newline."""
    pending = bytearray()
    for block in chunks:
        for i, part in enumerate(block.split(b"\n")):
            if i:
                yield pending.removesuffix(b"\r").decode("utf8")
                pending.clear()
            if len(pending) + len(part) > limit:
                raise ValueError("provider line exceeds limit")
            pending.extend(part)
    if pending:
        yield pending.removesuffix(b"\r").decode("utf8")


def _urgent_event(item, pipes):
    if item["op"] != "in":
        return True
    child = pipes.get(item["id"])
    if child is None:
        return True
    line = item["line"]
    # Only steady-state mid-turn text deltas are eligible for brief batching.
    return '"text_delta"' not in line or '"tool' in line or '"voice' in line


class Processes:
    def __init__(self, root, reaping=False):
        self.root = root
        self.reaping = reaping
        self.timed_out_add = None
        self.reap_signal = ""
        self.writer = sqlite_bridge.Writer()
        self.live = {}
        self.pipes = {}
        self.events = deque()
        self._bg_lock = threading.Lock()
        self._bg_events = deque()
        self.selector = selectors.DefaultSelector()
        self._wake_r, self._wake_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.selector.register(self._wake_r, selectors.EVENT_READ, ("wake", None))
        self.stopping = False
        self.repeated_stop = False
        self.stop_signal = ""
        self.caller = None
        self.env = dict(HOME=str(root), PATH="/usr/bin:/bin", LANG="C.UTF-8",
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0",
                        TICO_SYNTHETIC="1")

    def wake(self):
        if self._wake_w >= 0:
            try:
                os.write(self._wake_w, b"\x01")
            except OSError:
                pass

    def close(self):
        for child in list(self.pipes.values()):
            child.close_all(self.selector)
        self.pipes.clear()
        if self._wake_r >= 0:
            try:
                self.selector.unregister(self._wake_r)
            except (KeyError, ValueError):
                pass
            try:
                os.close(self._wake_r)
            except OSError:
                pass
            self._wake_r = -1
        if self._wake_w >= 0:
            try:
                os.close(self._wake_w)
            except OSError:
                pass
            self._wake_w = -1
        self.selector.close()
        self.writer.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _drain_bg(self):
        with self._bg_lock:
            while self._bg_events:
                self.events.append(self._bg_events.popleft())

    def _poll_once(self, timeout):
        now = time.monotonic()
        fallback = False
        for child in self.pipes.values():
            if not child.exited and child.pidfd < 0:
                fallback = True
                if child.reap_retry_at > now:
                    timeout = min(timeout, child.reap_retry_at - now)
                else:
                    timeout = min(timeout, 0.01)
        try:
            ready = self.selector.select(timeout)
        except InterruptedError:
            ready = []
        for key, _ in ready:
            kind, child = key.data
            if kind == "stdout":
                child.read_stdout(self.selector, self.events)
            elif kind == "stderr":
                child.read_stderr(self.selector)
            elif kind == "stdin":
                child.flush_stdin(self.selector)
            elif kind == "pidfd":
                child.try_reap(self.selector, self.events)
            elif kind == "wake":
                try:
                    os.read(self._wake_r, 4096)
                except OSError:
                    pass
        if fallback:
            now = time.monotonic()
            for child in list(self.pipes.values()):
                if not child.exited and child.pidfd < 0 and now >= child.reap_retry_at:
                    child.try_reap(self.selector, self.events)
        self._drain_bg()

    def background_git(self, key, proc):
        code = 1
        timed_out = False
        try:
            code = git_capture(proc, lambda: self.stopping or
                               (self.caller is not None and self.caller.poll() is not None),
                               cap=4096, err_cap=4096)[0]
        except subprocess.TimeoutExpired:
            timed_out = True
        except (OSError, ValueError):
            pass
        with self._bg_lock:
            self._bg_events.append(dict(op="exit", id=key, code=0 if code == 0 else 1, timed_out=timed_out))
        self.wake()

    def launch_git(self, key, cwd, args):
        # Open the working directory while the caller still owns its gates.
        proc = subprocess.Popen(["/usr/bin/git", *args], cwd=cwd, env=self.env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        try:
            threading.Thread(target=self.background_git, args=(key, proc), daemon=False).start()
        except RuntimeError as error:
            proc.kill()
            proc.wait()
            raise OSError("cannot monitor fixture git") from error
        return {}

    def action(self, req):
        op, key = req["op"], req.get("id", "")
        if op == "fixture_claude_quiet":
            return dict(quiet=quiet_claude(self.live.get(key)))
        if op == "sqlite":
            return sqlite_bridge.action(self.root, req, self.writer)
        if op == "fixture_acp_steps":
            return sqlite_bridge.acp_steps(self.root, req)
        if op == "sha256":
            data = base64.b64decode(req["base64"], validate=True) if "base64" in req else req["text"].encode("utf-8")
            return dict(hex=hashlib.sha256(data).hexdigest())
        if op == "poll":
            self._drain_bg()
            if not self.events:
                timeout = min(req["ms"], 1000) / 1000
                self._poll_once(timeout)
                # Briefly coalesce steady-state mid-turn streaming deltas across
                # concurrent children without delaying first text, controls or HTTP.
                if (req.get("coalesce") is True and req["ms"] >= 5 and not self.stopping
                        and 0 < len(self.events) < 64
                        and len(self.live) >= 2
                        and not any(_urgent_event(ev, self.pipes) for ev in self.events)):
                    deadline = time.monotonic() + 0.002
                    while len(self.events) < 64 and not self.stopping:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            break
                        before = len(self.events)
                        self._poll_once(rem)
                        if len(self.events) == before:
                            break
                        if any(_urgent_event(self.events[i], self.pipes) for i in range(before, len(self.events))):
                            break
            elif len(self.events) < 512:
                # Drain a full batch before reading more provider output.
                self._poll_once(0)
            batch = []
            for _ in range(512):
                if not self.events:
                    break
                item = self.events.popleft()
                if item["op"] == "exit":
                    ended = self.live.pop(item["id"], None)
                    if ended and ended.selection is not None:
                        ended.selection.close()
                    pipe = self.pipes.pop(item["id"], None)
                    if pipe is not None:
                        pipe.close_all(self.selector)
                batch.append(item)
            response = dict(events=batch, stopping=self.stopping, repeated_stop=self.repeated_stop,
                            live=len(self.live))
            if "svc-auth-agy-usage" in self.live:
                response["usage_reader"] = True
            if self.stop_signal:
                response["stop_signal"] = self.stop_signal
            if self.reaping and self.reap_signal:
                response["reap_signal"] = self.reap_signal
                self.reap_signal = ""
            return response
        if op == "clone":
            args, cwd = req["args"], below(self.root, req["cwd"])
            if (self.stopping or self.reaping or not re.fullmatch(r"svc-fetch-[0-9]+", key)
                    or cwd != self.root / req["cwd"] or not (cwd / ".git").is_dir()
                    or len(args) != 6 or args[:5] != ["clone", "-q", "--no-local", "--", "."]):
                raise ValueError("invalid background clone")
            clone_target(self.root, cwd, req)
            # A pending git_capture must finish reaping even during shutdown.
            return self.launch_git(key, cwd, args)
        if op in ("git", "copy_ref"):
            def cancelled():
                return self.stopping or (self.caller is not None and self.caller.poll() is not None)
            if cancelled():
                return dict(error="fixture stopped")
            args = req["args"]
            cwd = below(self.root, req["cwd"])
            if op == "copy_ref" and (self.reaping or not re.fullmatch(r"svc-copy-[0-9]+", key)
                    or cwd != self.root / req["cwd"] or len(args) != 4 or args[0] != "update-ref"
                    or not args[1].startswith("refs/rattle/wip/")):
                raise ValueError("invalid background copy")
            job = re.fullmatch("jobs/[0-9a-fA-F-]{36}/new", cwd.relative_to(self.root).as_posix())
            sync = len(args) == 7 and args[:5] == ["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--"]
            advance = args == ["merge", "--ff-only", "--no-edit", "refs/rattle/fetched"]
            merging = "merge_draft" in req
            joining = req.get("note_objects") is True or merging
            if merging:
                if op != "git" or not merge_operation(self.root, cwd, args, req):
                    raise ValueError("invalid draft operation")
            elif joining:
                if (op != "git" or not note_operation(self.root, cwd, args) or
                        ("input" in req) != (args[0] in ("hash-object", "mktree"))):
                    raise ValueError("invalid note operation")
            elif op == "git" and (fixture_git(self.root, cwd, args) or marked_git(self.root, cwd, args) or initial_copy(self.root, cwd, args)):
                pass
            elif args in INSTRUCTION_READS or args == ALIAS_PROBE:
                raise ValueError("expected generated base for instruction probe")
            elif op == "git" and args[:3] == ["update-ref", "--no-deref", "-d"]:
                pending, self.timed_out_add = self.timed_out_add, None
                if (not pending or (cwd, req.get("rollback_add"), args) != pending):
                    raise ValueError("expected one matching timed-out session add")
            elif len(args) == 4 and args[0] == "update-ref":
                location = cwd.relative_to(self.root).parts
                if not ((location == ("worktree-source",) or
                         (len(location) >= 2 and location[0] == "projects"))
                        and re.fullmatch(r"refs/rattle/wip/[a-zA-Z0-9_-]{1,100}", args[1])
                        and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", args[2])
                        and int(args[2], 16) and len(args[2]) == len(args[3])
                        and re.fullmatch(r"[0-9a-f]+", args[3])):
                    raise ValueError("expected conditional local fixture backup")
                # A concurrent symbolic ref must never redirect this update.
                args = ["update-ref", "--no-deref", *args[1:]]
                if op == "copy_ref":
                    return self.launch_git(key, cwd, args)
            elif sync or advance:
                marker = cwd / ".git" / "rattle-managed"
                if (not cwd.name.startswith("bot-") or marker.is_symlink() or
                        below(self.root, marker) != marker or not marker.is_file() or marker.stat().st_size > 1200):
                    raise ValueError("expected managed synthetic repository")
                source, revision = marker.read_text().splitlines()
                if not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", revision):
                    raise ValueError("invalid managed revision")
                if sync:
                    repo = below(self.root, source)
                    if (args[6] != "HEAD:refs/rattle/fetched" or not repo.is_dir()
                            or repo != below(self.root, cwd / args[5])):
                        raise ValueError("invalid synthetic fetch")
                    args[5] = str(repo)
                elif advance:
                    # A local ignore rule must never let the managed fast-forward
                    # overwrite a draft. Leave any existing stash untouched.
                    args = [*args[:-1], "--no-overwrite-ignore", "--no-autostash", args[-1]]
            elif args[:2] == ["worktree", "move"] or (args and args[0] == "hash-object"):
                if not (disk_blobs(self.root, cwd, args) or
                        registered_task(self.root, cwd, args, req.get("worktree_marker"))):
                    raise ValueError("invalid generated checkout operation")
            elif args[:2] == ["ls-tree", "-rz"]:
                if (len(args) != 3 or not re.fullmatch("[0-9a-f]{40}", args[2])
                        or not cwd.is_relative_to(self.root / "disk-fixture/tmp")):
                    raise ValueError("invalid disk fixture tree")
            elif args in (["remote", "get-url", "origin"], ["for-each-ref", "refs/stash"]):
                if not cwd.is_relative_to(self.root / "disk-fixture"):
                    raise ValueError("invalid disk fixture")
            elif job and args in (["init", "-q"], ["checkout", "-q", "--detach", "FETCH_HEAD"]):
                pass
            elif job and len(args) == 8 and args[:6] == ["fetch", "-q", "--depth", "1", "--no-tags", "--"]:
                if not args[6].startswith("../../../") or not re.fullmatch("[a-fA-F0-9]{40}", args[7]):
                    raise ValueError("invalid local source")
                args[6] = str(below(self.root, cwd / args[6]))
            elif len(args) == 6 and args[:5] == ["clone", "-q", "--no-local", "--", "."]:
                dest = below(self.root, cwd / args[5])
                if ".rattle-fetch" in dest.relative_to(self.root).parts[:-1] or "clone_identity" in req:
                    clone_target(self.root, cwd, req)
                elif CLONE_DIRS.isdisjoint(dest.relative_to(self.root).parts[:-1]):
                    raise ValueError("invalid temporary checkout")
            elif args in (["remote"], ["remote", "remove", "origin"]):
                if CLONE_DIRS.isdisjoint(cwd.relative_to(self.root).parts[:-1]):
                    raise ValueError("not a temporary checkout")
            elif not args or args[0] not in GIT:
                raise ValueError("unknown git operation")
            if args[:2] in (["worktree", "add"], ["worktree", "remove"]):
                below(self.root, cwd / args[args.index("--") + 1])
            git_env = self.env
            pending = None
            if "session_add" in req:
                self.timed_out_add = None
                nonce = req["session_add"]
                if (op != "git" or len(args) != 7 or args[:3] != ["worktree", "add", "-b"]
                        or args[4] != "--" or not re.fullmatch(r"[0-9a-f-]{36}", nonce)
                        or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", args[6])):
                    raise ValueError("invalid session creation")
                branch = args[3].split("/")
                if (len(branch) != 3 or branch[0] != "rattle-session"
                        or cwd != self.root / "projects" / ("bot-" + branch[1])
                        or branch[2] in ("", ".", "..")
                        or below(self.root, cwd / args[5]) != self.root / "projects/sessions" / cwd.name / branch[2]):
                    raise ValueError("session creation does not match checkout")
                git_env = dict(self.env, GIT_COMMITTER_NAME="Session", GIT_COMMITTER_EMAIL=nonce+"@example.invalid")
                pending = (cwd, nonce, ["update-ref", "--no-deref", "-d", "refs/heads/"+args[3], args[6]])
            if args[0] in ("commit", "commit-tree") or args == ["stash", "create"]:
                git_env = dict(self.env, GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
                               GIT_AUTHOR_EMAIL="fixture@example.invalid", GIT_COMMITTER_EMAIL="fixture@example.invalid")
            if joining:
                git_env = dict(git_env, GIT_NO_REPLACE_OBJECTS="1")
            stream = None
            try:
                if joining and "input" in req:
                    data = req["input"].encode("utf-8")
                    if len(data) > 1 << 20:
                        raise ValueError("Git object too large")
                    stream = tempfile.TemporaryFile(dir=self.root)
                    stream.write(data)
                    stream.seek(0)
                proc = subprocess.Popen(
                    ["/usr/bin/git", *args],
                    cwd=cwd, env=git_env,
                    stdin=stream or subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True)
            finally:
                if stream:
                    stream.close()
            try:
                code, data, _ = git_capture(proc, cancelled, cap=(1 << 20) if joining else
                                            4096 if args in INSTRUCTION_READS else 256 << 20)
            except subprocess.TimeoutExpired:
                self.timed_out_add = pending
                raise
            if merging and args[0] == "merge-tree":
                return dict(code=code, text=data.decode("utf-8"))
            if code:
                return dict(error=f"git {args[0]} failed ({code})")
            return dict(text=data.decode("utf-8"))
        if op == "spawn":
            if key in self.live or req["provider"] not in PROVIDERS:
                raise ValueError("invalid child")
            if req["provider"] == "pi" and (self.root / "fake/pi.py").is_symlink():
                return dict(error="Pi fixture refused before allocation")
            script = below(self.root, "fake/" + req["provider"] + ".py")
            # A missing fixture would otherwise start Python successfully
            # and look like a provider that exited after taking the prompt.
            if (req["provider"] == "claude" and script == self.root / "fake/claude.py"
                    and not script.exists()):
                return dict(error="provider file absent before allocation")
            cwd = below(self.root, req.get("cwd") or ".")
            env = self.env.copy()
            if req["provider"] == "agy_usage":
                relative = req["cwd"]
                if (key != "svc-auth-agy-usage" or req["args"] != ["--log-file", "usage.log", "usage", "--json"]
                        or not re.fullmatch(r"state-[a-zA-Z0-9._-]{1,194}/agy-scratch/usage-[0-9a-f-]{36}", relative)
                        or cwd != self.root / relative or not cwd.is_dir()
                        or cwd.stat().st_mode & 0o777 != 0o700):
                    raise ValueError("invalid synthetic usage home")
                env.update(HOME=str(cwd), AGY_CLI_DISABLE_AUTO_UPDATE="true")
            if req["provider"] in ("pi", "codex", "claude", "antigravity", "login"):
                temp = self.root / "computer-tmp"
                if temp.is_dir() and below(self.root, temp) == temp:
                    env["TMPDIR"] = str(temp)
            if "scratch" in req:
                value = req["scratch"]
                if (req["provider"] != "login" or req["args"] != ["verify", "antigravity", ""]
                        or not isinstance(value, str)
                        or not re.fullmatch(r"state-[a-zA-Z0-9._-]{1,194}/agy-scratch/check-[0-9a-f-]{36}", value)
                        or cwd.parent != self.root / Path(value).parts[0]
                        or below(self.root, value) != self.root / value
                        or not (self.root / value).is_dir()
                        or (self.root / value).stat().st_mode & 0o777 != 0o700):
                    raise ValueError("invalid synthetic check scratch")
                env["TICO_FIXTURE_AGY_SCRATCH"] = str(self.root / value)
            if req["provider"] == "tool" and req.get("env"):
                argv = req["args"]
                if (cwd != self.root or not re.fullmatch(r"svc-runtime-[0-9]+", key)
                        or len(argv) != 3 or argv[:2] != ["probe", "antigravity"]
                        or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", argv[2]) or argv[2] in (".", "..")
                        or req["env"] != {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}):
                    raise ValueError("invalid synthetic probe environment")
                env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
            if req["provider"] == "login" and req.get("cwd") not in ("", ".", None):
                # The scheduler selects a generated home. Never resolve an
                # alias to another fixture's directory for a profile job.
                relative = req["cwd"]
                if (not re.fullmatch(r"(?:profiles/[a-zA-Z0-9_][a-zA-Z0-9._-]{0,199}|"
                                     r"state-[a-zA-Z0-9._-]+/acp-plan-[0-9a-f-]{36})", relative)
                        or cwd != self.root / relative or not cwd.is_dir()):
                    raise ValueError("invalid synthetic login directory")
                home = cwd
                argv = req["args"]
                if relative.startswith("profiles/") and (argv == ["claude"] or argv[1:2] == ["claude"]):
                    home = cwd / "claude"
                    if below(self.root, home) != home or not home.is_dir():
                        raise ValueError("invalid synthetic profile home")
                if (relative.startswith("profiles/") and argv[:1] in (["read"], ["status"])
                        and argv[1:] == ["codex", cwd.name]):
                    profile = cwd / "codex"
                    if below(self.root, profile) != profile or not profile.is_dir():
                        raise ValueError("invalid synthetic status directory")
                    env["CODEX_HOME"] = str(profile)
                env["HOME"] = str(home)
            if req["provider"] in ("pi", "codex", "claude", "antigravity"):
                for name, value in req.get("env", {}).items():
                    if name in ("TICO_LEASE_FILE", "TICO_SKILLS_DIR"):
                        if not re.fullmatch(r"state-[a-zA-Z0-9._-]+/[a-zA-Z0-9_./-]+", value):
                            raise ValueError("expected synthetic provider files")
                        path = below(self.root, value)
                        if self.root / value != path or ".." in Path(value).parts:
                            raise ValueError("invalid synthetic provider path")
                        env[name] = str(path)
                    elif name in ("HUB_WORKSPACE", "TICO_PROJECTS_DIR"):
                        if (value != cwd.relative_to(self.root).as_posix() or not (
                                (value.startswith(".rattle-personal/") and cwd.name.startswith("page-")) or
                                re.fullmatch(r"state-[a-zA-Z0-9._-]+/tmp/relationship-runs/[a-zA-Z0-9._-]+", value))):
                            raise ValueError("invalid disposable directory")
                        env[name] = str(cwd)
                    elif name == "TICO_FIXTURE_AGY_SCRATCH":
                        raise ValueError("check scratch cannot be supplied by a turn")
                    elif name == "HUB_BOT" or re.fullmatch(r"TICO_FIXTURE_[A-Z0-9_]+", name):
                        if not isinstance(value, str) or len(value) > 4096 or "\0" in value:
                            raise ValueError("invalid fixture environment")
                        env[name] = value
            if req["provider"] == "rewrite":
                if not re.fullmatch(r"\.rattle-rewrites/temp-[0-9]+/work", cwd.relative_to(self.root).as_posix()):
                    raise ValueError("invalid inbox rewrite directory")
                home = below(self.root, cwd.parent / "home")
                if home.parent != cwd.parent or not home.is_dir():
                    raise ValueError("invalid inbox rewrite home")
                env["HOME"] = str(home)
            if req["provider"] == "watcher":
                for name in ("TICO_WATCHER", "TICO_WATCHER_STATE", "HUB_BOT"):
                    if name in req.get("env", {}):
                        env[name] = req["env"][name]
            if req["provider"] == "job":
                if not re.fullmatch("jobs/[0-9a-fA-F-]{36}/work", cwd.relative_to(self.root).as_posix()):
                    raise ValueError("invalid job working directory")
                env.update(HOME=str(cwd), TICO_JOB_ID=cwd.parent.name,
                           TMPDIR=str(cwd.parent / "tmp"), OUT=str(cwd.parent / "out"))
            if self.reaping and (key != "fixture-reap" or req["provider"] != "claude"):
                raise ValueError("expected fake Claude")
            record = self.root / "fixture-reap.status" if self.reaping else None
            if "watch_directory" in req:
                folder = req["watch_directory"]
                if (self.reaping or req["provider"] != "claude" or
                        not re.fullmatch(r"turn-[a-zA-Z0-9._-]{1,200}", key) or
                        not re.fullmatch(r"state-[a-zA-Z0-9._-]{1,220}", folder) or
                        below(self.root, folder) != self.root / folder):
                    raise ValueError("invalid synthetic watch")
                record = self.root / folder / ("watch-" + key[5:] + ".status")
                env.update(TICO_FIXTURE_WATCH_DIR=folder, TICO_FIXTURE_WATCH_ID=key[5:])
            scope_pid = req.get("scope_pid") is True and req["provider"] in ("pi", "codex", "claude", "antigravity")
            observe = req["provider"] == "claude" and req.get("observe_eof") is True
            owned = observe and key.startswith("turn-")
            try:
                proc = launch(self.root, cwd, script, req["args"], env, record, scope_pid or owned)
            except StatusOpenFailed:
                return dict(error="fixture process record unavailable")
            proc.fixture_claude = owned
            self.live[key] = proc
            self.pipes[key] = ChildStream(key, proc, observe, self.selector)
            if req["provider"] == "job" or scope_pid:
                return dict(pid=proc.worker_pid)
        elif op == "out":
            if "encoded" in req:
                line = req["encoded"]
                if not isinstance(line, str) or "\n" in line or "\r" in line:
                    raise ValueError("expected one provider record")
                self.pipes[key].offer((line,), self.selector)
            else:
                self.pipes[key].offer(req["frame"], self.selector)
        elif op == "close":
            if key in self.live:
                self.pipes[key].offer(None, self.selector)
        elif op == "signal":
            if key in self.live:
                signals = {"TERM": signal.SIGTERM, "INT": signal.SIGINT, "KILL": signal.SIGUSR2}
                if self.live[key].can_keep:
                    signals["KEEP"] = signal.SIGUSR1
                    selection = self.live[key].selection
                    if req["signal"] == "KEEP" and selection is not None:
                        pids = req.get("pids")
                        if (not isinstance(pids, list) or not 1 <= len(pids) <= 32 or
                                any(type(pid) is not int or not 1 < pid < 2**31 for pid in pids) or
                                len(set(pids)) != len(pids) or selection.closed):
                            raise ValueError("invalid fixture watch selection")
                        # One atomic write before the wake-up. A receipt can
                        # only exclude one of this reaper's own children.
                        packet = struct.pack(f"={len(pids)}i", *pids)
                        with selection:
                            if selection.write(packet) != len(packet):
                                raise ValueError("incomplete fixture watch selection")
                self.live[key].send_signal(signals[req["signal"]])
        else:
            raise ValueError("unknown operation")
        return {}


def main():
    # The runner owns -h and --help, including help for nested commands.
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    args, command = parser.parse_known_args()
    root = args.root.resolve(strict=True)
    if root.parent != Path("/tmp").resolve() or not root.name.startswith("runner-rattle-"):
        parser.error("expected a disposable runner-rattle- directory in /tmp")
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        parser.error("temporary directory must be private")
    os.umask(0o077)
    children = Processes(root, command[:1] == ["--reap"])
    def shutdown(signo, _):
        if children.reaping:
            children.reap_signal = "INT" if signo == signal.SIGINT else "TERM"
        if children.stopping:
            children.repeated_stop = True
        else:
            children.stop_signal = "INT" if signo == signal.SIGINT else "TERM"
        children.stopping = True
        children.wake()
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    if children.reaping:
        def keep_signal(*_):
            children.reap_signal = "KEEP"
            children.wake()
        signal.signal(signal.SIGUSR1, keep_signal)
    proc = subprocess.Popen([str(args.binary.resolve(strict=True)), *command],
                            cwd=root, env=children.env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, start_new_session=True)
    children.caller = proc
    try:
        if "git-credential" in command:
            # Store and erase can finish without consuming fixture input.
            # Preserve the helper's status even when it has already exited.
            try:
                for line in sys.stdin:
                    if not line.strip():
                        break
                    proc.stdin.write(line)
                proc.stdin.write("\n")
                proc.stdin.flush()
            except BrokenPipeError:
                pass
        for line in proc.stdout:
            if not line.startswith("@"):
                print(line, end="", flush=True)
                continue
            try:
                reply = children.action(json.loads(line[1:]))
            except (KeyError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
                reply = dict(error=type(exc).__name__)
            try:
                send(proc.stdin, reply)
            except BrokenPipeError:
                # A crash while a supervisor reply is pending closes stdin.
                return proc.wait(timeout=5)
        return proc.wait()
    finally:
        if proc.poll() is None:
            stop(proc)
        for child in children.live.values():
            stop(child)
        children.close()


if __name__ == "__main__":
    sys.exit(main())
