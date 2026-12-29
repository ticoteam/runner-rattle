"""Only generated fixture names and files are used, including protected names."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


GB = 1024**3
NOW = int(time.time())
DAY = 86_400
BINARY = str(Path(sys.argv[1]).resolve())
CLOSED = dict(owner="bot:a", task_id="ticket", task_status="done", path="tasks/x/checkout")
BASE = dict(total_bytes=100 * GB, free_bytes=GB, now=NOW, held=[], mounts=[], keep=[],
            assigned=["bot-here"], worktrees=[CLOSED])


def check(root, op, **fields):
    req = dict(BASE, op=op)
    req.update(fields)
    if op in ("apply", "migrated"):
        req.setdefault("recheck", dict(req))
    result = subprocess.run([BINARY, "--disk"], cwd=root, capture_output=True, text=True,
                            input=json.dumps(req) + "\n", timeout=12)
    assert result.returncode == 0, "disk command failed"
    assert str(root) not in result.stdout
    return json.loads(result.stdout)


def decide(root):
    for volume in (1, 9, 40, 67, 100, 400, 1000):
        size = volume * GB
        low = min(size // 4, 40 * GB, max(10 * GB, size // 100 * 15))
        daily = size // 100 * 35
        for free, mode in [(low - 1, "low"), (low, "daily"), (daily - 1, "daily"), (daily, "idle")]:
            out = check(root, "threshold", total_bytes=size, free_bytes=free)
            assert (out["low_bytes"], out["sweep_bytes"], out["mode"]) == (low, daily, mode)
    assert check(root, "threshold", last_low=NOW - 1799)["mode"] == "idle"
    assert check(root, "threshold", last_low=NOW - 1800)["mode"] == "low"
    assert check(root, "threshold", free_bytes=25 * GB, last_daily=NOW - DAY + 1)["mode"] == "idle"
    assert check(root, "threshold", free_bytes=25 * GB, last_daily=NOW - DAY)["mode"] == "daily"
    assert check(root, "threshold", last_daily=NOW)["mode"] == "low"
    assert check(root, "folder", folder="missing") == "unknown"
    assert check(root, "folder", folder="x") == "closed"
    for changes, state in [
        (dict(owner="human"), "kept"), (dict(task_status="open"), "open"),
        (dict(busy=True), "running"), (dict(detail={"cleanup_gave_up": True}), "kept"),
        (dict(task_status="open", bot_state="archived"), "closed"),
        (dict(task_status="open", detail={"delete_requested": True}), "closed"),
    ]:
        links = [CLOSED, dict(CLOSED, **changes)]
        assert check(root, "folder", folder="x", worktrees=links) == state
    assert check(root, "folder", folder="x", busy_bots=["a"]) == "running"
    assert check(root, "folder", folder="x", busy_tasks=["ticket"]) == "running"
    report = dict(classes=[dict(kind="tmp", reclaimed_bytes=1, bytes=5)], volumes=[], blocked=[])
    assert check(root, "compact", report=report) == dict(classes=[dict(kind="tmp", bytes=5)])
    print("disk thresholds, cadence, mixed ownership and legacy report passed")


def make(root, rel, content="abc", age=DAY * 3):
    path = root / "disk-fixture" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    for entry in [path, *path.parents]:
        if entry == root / "disk-fixture":
            break
        os.utime(entry, (NOW - age, NOW - age))
    return path


def prep(root):
    (root / "disk-fixture").mkdir()
    (root / "disk-fixture" / ".synthetic").write_text("disposable-disk-fixture-v1")


def ordinary(root):
    assert check(root, "apply")["op"] == "refused"
    prep(root)
    clean = [
        make(root, "tmp/expired/data", age=14_401),
        make(root, "workspace/bot-gone.data/old"),
        make(root, "workspace/emp-gone.data/old"),
        make(root, "workspace/tasks/x/checkout/node_modules/lib.js"),
        make(root, "workspace/tasks/x/checkout/venv/pyvenv.cfg"),
        make(root, "workspace/tasks/x/checkout/target/CACHEDIR.TAG",
             "Signature: 8a477f597d28d172789f06886806bc55"),
        make(root, "home/.cache/pip/archive.whl"),
        make(root, "home/.cargo/registry/cache/jsontoken.crate"),
    ]
    kept = [
        make(root, "tmp/at-cutoff/data", age=14_400), make(root, "tmp/.dot/file"),
        make(root, "tmp/tico-personal-fixture/file"), make(root, "tmp/busy/data"),
        make(root, "tmp/mounted/other"), make(root, "tmp/retained/data"),
        make(root, "tmp/held/child"), make(root, "tmp/checkout/.git/config"),
        make(root, "workspace/bot-here.data/tmp"), make(root, "workspace/other.data/tmp"),
        make(root, "workspace/tasks/y/node_modules/file"),
        make(root, "workspace/tasks/x/.left-behind/slot/files/node_modules/left/index.js"),
        make(root, "workspace/tasks/x/checkout/.left-behind/slot/files/node_modules/package.json"),
        make(root, "workspace/tasks/x/checkout/source.js"),
        make(root, "workspace/tasks/x/checkout/untagged/data"),
        make(root, "home/.cache/not-allowed/file"), make(root, "home/.codex/file"),
        make(root, "home/.cache/uv/credentials-test"),
        make(root, "home/.npm/_cacache/fake.key"), make(root, "home/.cache/yarn/id_rsa"),
        make(root, "tmp/credentials-fake"), make(root, "tmp/secret/auth.json"),
        make(root, "tmp/hardlink/data"),
    ]
    (root / "disk-fixture/tmp/link").symlink_to(kept[-2].parent, target_is_directory=True)
    (root / "disk-fixture/tmp/hardlink2").hardlink_to(kept[-1])
    settings = dict(held=["tmp/busy/data", "tmp/held"], mounts=["tmp/mounted/child"],
                    keep=["tmp/retained/data"])
    plan = check(root, "plan", **settings)
    assert plan["candidate_count"] == len(clean)
    assert all(path.exists() for path in clean + kept)
    assert len(plan["blocked"]) <= 5
    size = sum(p.stat().st_size for p in clean)
    report = check(root, "apply", **settings)
    assert all(not path.exists() for path in clean)
    assert all(path.exists() for path in kept)
    assert report["freed_bytes"] == size and report["free_after_bytes"] == size + GB
    assert check(root, "apply", **settings)["candidate_count"] == 0
    print("disk candidate classes, denial rules, retained paths and repeated cleanup passed")


def recheck(root):
    prep(root)
    paths = [
        make(root, "tmp/scratch/file"),
        make(root, "workspace/bot-later.data/file"),
        make(root, "workspace/tasks/x/node_modules/index.js"),
        make(root, "home/.cache/pip/wheel"),
    ]
    assert check(root, "plan")["candidate_count"] == 4
    live = dict(BASE, assigned=["bot-later"], busy_tasks=["ticket"], held=["tmp/scratch/file"],
                keep=["home"])
    result = check(root, "apply", recheck=live)
    assert result["freed_bytes"] == 0 and len(result["blocked"]) == 4
    assert check(root, "apply", recheck={})["freed_bytes"] == 0
    assert all(path.exists() for path in paths)
    assert check(root, "apply", held=None)["freed_bytes"] == 0
    print("disk rechecks for busy owners, reassignment, held paths and unknown snapshots passed")


def daily(root):
    prep(root)
    older = make(root, "tmp/older", age=DAY + 2)
    newer = make(root, "tmp/newer", age=DAY + 1)
    young = make(root, "tmp/same-day", age=DAY)
    task = make(root, "workspace/tasks/x/node_modules/file")
    daily_limit = BASE["total_bytes"] // 100 * 35
    result = check(root, "apply", free_bytes=daily_limit - 1)
    assert result["mode"] == "daily" and result["freed_bytes"] == 3
    assert not older.exists() and newer.exists() and young.exists() and task.exists()
    assert check(root, "apply", free_bytes=daily_limit)["mode"] == "idle"
    print("daily age, ordering and early stop passed")


def migrated(root):
    prep(root)
    projects, caches = [], []
    for n in range(14):
        project = f"workspace/bot-departed.data/p{n}"
        projects.append(project)
        for leaf in (".git/HEAD", "package.json", "package-lock.json"):
            make(root, f"{project}/{leaf}")
        age = 2 * DAY + 14 - n
        caches.append(make(root, f"{project}/node_modules/.package-lock.json", age=age))
    config = dict(checked_projects=projects, shared=[str(projects[12])], free_bytes=90 * GB)
    live = dict(BASE, **config)
    live["held"] = [projects[13]]
    report = check(root, "migrated", recheck=live, **config)
    assert report["more"] and report["classes"][0]["count"] == 10
    assert all(not path.exists() for path in caches[:10])
    assert all(path.exists() for path in caches[10:])
    report = check(root, "migrated", recheck=live, **config)
    assert report["classes"][0]["count"] == 2
    assert caches[12].exists() and caches[13].exists()
    live["assigned"] = ["bot-departed"]
    live["held"] = []
    assert check(root, "migrated", recheck=live, **config)["freed_bytes"] == 0
    print("departed project caches checked, oldest first in bounded passes")


def task_locks(root):
    prep(root)
    registry = root / "disk-fixture/workspace/.rattle-worktrees"
    registry.mkdir(parents=True)
    cache = make(root, "workspace/tasks/x/checkout/node_modules/payload", "owned")
    sibling = dict(CLOSED, path="tasks/x/second", task_id="related", owner="bot:b")
    links = [CLOSED, sibling, CLOSED]
    request = dict(worktrees=links, live_turns=[])
    assert check(root, "plan", **request)["candidate_count"] == 1
    guard = os.open(registry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ignored = check(root, "apply", **request)
        assert ignored["blocked"] == [dict(kind="finished_task_cache", cause="in_use", count=1, bytes=5)]
        assert cache.read_text() == "owned"
    finally:
        os.close(guard)
    for active in [
        dict(bot="bot:b", task=dict(id="related"), lane="task:parent"),
        dict(bot="bot:review", task=dict(id="related"), lane="task:related"),
        dict(bot="bot:b", lane="main"),
        dict(bot="bot:a", task=dict(id="other", session_task_id="ticket"), lane="task:other"),
        dict(bot="unknown", lane="main"),
    ]:
        live = dict(BASE, worktrees=links, live_turns=[active])
        assert check(root, "apply", recheck=live, **request)["freed_bytes"] == 0
        assert cache.read_text() == "owned"
    for details in [dict(detail_json='{"cleanup_gave_up":true}'), dict(detail_json=dict(error="hold")),
                    dict(detail_json="{"), dict(detail_json="{}", detail={})]:
        live = dict(BASE, worktrees=[CLOSED, dict(sibling, **details)])
        assert check(root, "apply", recheck=live, **request)["freed_bytes"] == 0
    for current in [[CLOSED], [CLOSED, dict(sibling, owner="bot:c")],
                    [CLOSED, dict(sibling, path=CLOSED["path"])]]:
        live = dict(BASE, worktrees=current)
        assert check(root, "apply", recheck=live, **request)["freed_bytes"] == 0
        assert cache.read_text() == "owned"
    # The same registration occurs twice. Taking the shared gate once
    # prevents self-contention. A different task and owner can keep running.
    unrelated = dict(bot="bot:other", task=dict(id="unrelated"), lane="task:unrelated")
    live = dict(BASE, worktrees=links, live_turns=[unrelated])
    assert check(root, "apply", recheck=live, **request)["freed_bytes"] == 5
    assert not cache.exists()
    print("task registry contention, duplicate links, late subtask and reviewer holds passed")


for scenario in [decide, ordinary, recheck, daily, migrated, task_locks]:
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        scenario(Path(temp))


def git_trace(root):
    sequences = dict(late=[], editing=[], stale=[])
    for line in (root / "trace.jsonl").read_text().splitlines():
        case, verb = json.loads(line)
        sequences[case].append(verb)
    for case, names in sequences.items():
        print("disk fixture", case, " ".join(names), flush=True)
    for case, injection in [("late", "insert-lock"), ("editing", "overwrite")]:
        names = sequences[case]
        assert names.count("rev-list") == 2 and names.count(injection) == 1
        index = names.index(injection)
        assert names[index - 1] == "rev-list" and names[:index].count("rev-list") == 2
        assert names[:index].count("hash-object-match") == 1
        if case == "late":
            assert names[-1] == "insert-lock"
        else:
            assert names[index + 1] in ("probe-edited", "probe-clean")
            assert any(name in ("status-clean", "status-edited") for name in names[index + 2:])
            assert names[-1] in ("hash-object-changed", "status-edited")
    assert "status-clean" in sequences["stale"]
    assert sequences["stale"][-1] == "hash-object-changed"


def supervised(root, op, late=False, **fields):
    request = dict(BASE, op=op, shared=[])
    request.update(fields)
    request["recheck"] = dict(request)
    (root / "disk-fixture" / "request.json").write_text(json.dumps(request))
    host = Path(__file__).resolve().parents[2] / "supervisor.py"
    if late:
        host = Path(__file__).with_name("during.py")
    proc = subprocess.run(
        [sys.executable, str(host), "--root", str(root), "--binary", BINARY, "--disk-git"],
        capture_output=True, timeout=50, text=True,
    )
    if late:
        git_trace(root)
    assert not proc.returncode and str(root) not in proc.stdout
    return json.loads(proc.stdout)


def package_records(root):
    prep(root)
    py = "home/.cache/uv/archive-v0/generated"
    crate = "home/.cargo/registry/src/example/demo-1.0"
    source = b"class Demo: pass\n"
    sample = b"{}\n"
    rust = b"pub struct Demo;\n"

    def member(name, data):
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        return f"{name},sha256={digest},{len(data)}\n"

    wheel = make(root, f"{py}/demo/credentials.py", source.decode())
    example = make(root, f"{py}/demo/auth.json", sample.decode())
    record = make(root, f"{py}/demo-1.0.dist-info/RECORD",
                  member("demo/credentials.py", source) + member("demo/auth.json", sample) +
                  "demo/hosts.yml,,\n" + member("profile/Login Data", sample))
    item = make(root, f"{crate}/src/credentials.rs", rust.decode())
    table = make(root, f"{crate}/.cargo-checksum.json",
                 json.dumps(dict(files={"src/credentials.rs": hashlib.sha256(rust).hexdigest()})))
    assert not check(root, "apply")["freed_bytes"]  # no supervisor for the line protocol
    assert supervised(root, "plan")["candidate_count"] == 2
    for name in ["demo/credentials.json", "demo/hosts.yml", "profile/Login Data", "id_ed25519"]:
        other = make(root, f"{py}/{name}", sample.decode())
        assert supervised(root, "plan")["candidate_count"] == 1
        other.unlink()
    item.write_text("changed")
    example.write_text("changed")
    assert not supervised(root, "apply")["freed_bytes"]
    assert wheel.exists() and item.exists()
    item.write_bytes(rust)
    example.write_bytes(sample)
    held = root / "external-record"
    record.rename(held)
    record.symlink_to(held)
    os.link(table, root / "copy-of-table")
    assert not supervised(root, "apply")["freed_bytes"]
    record.unlink()
    held.rename(record)
    (root / "copy-of-table").unlink()
    assert supervised(root, "apply")["freed_bytes"] > 0
    assert not any(p.exists() for p in [wheel, example, item, record, table])
    print("Disposable package caches required matching checksums and regular metadata")


def protected_names(root):
    prep(root)
    # Generated sentinel labels only. No actual operator files are copied.
    protected = [
        "credentials.json", "credentials", ".credentials.json", "auth.json",
        "src/credentials/local/server.key", "src/credentials/settings.json",
        "lib/site-packages/demo/auth.json", "node_modules/demo/auth.json",
        "node_modules/demo/profile/Login Data", "profile/Cookies", "profile/Local State",
        ".config/chromium/default/item", ".mozilla/data", ".claude.json", ".pypirc",
        ".local/share/keyrings/item", ".yarnrc.yml", ".password-store/item", ".ssh/data",
        "state-fixture/runner.json",
    ]
    paths = [make(root, f"tmp/scratch-{i}/{name}") for i, name in enumerate(protected)]
    dummy = make(root, "tmp/retained/browser/item")
    (dummy.parent / "linked").symlink_to(paths[0])
    package = "tmp/environment/site-packages"
    make(root, f"{package}/demo-1.0.dist-info/RECORD", "demo/test.py,,\n")
    make(root, f"{package}/demo/test.py")
    assert check(root, "plan")["candidate_count"] == 1
    paths.append(make(root, f"{package}/demo/auth.json"))
    assert check(root, "apply")["candidate_count"] == 0
    assert all(path.exists() for path in paths) and dummy.exists()
    print("Disposable browser, package and retained directory sentinels prevented removal")


def managed_base(root):
    prep(root)
    workspace = root / "disk-fixture/workspace"
    gate = None
    env = dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
    links = []
    for name in ("app", "lib"):
        repo = workspace / "repos" / ("acme__" + name)
        repo.mkdir(parents=True)
        for args in [("init", "-q", "-b", "main"), ("commit", "--allow-empty", "-qm", "seed")]:
            subprocess.run(["git", *args], cwd=repo, env=env, check=True, timeout=10)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, env=env, text=True, timeout=5).strip()
        key = "acme/" + name
        marker = repo / ".git/tico-managed"
        record = dict(name=key, revision=head, adopted=False)
        marker.write_text(json.dumps(record))
        gate = repo / ".git/tico-lock-recovery"
        links.append(dict(CLOSED, repo=key, path="tasks/x/" + name))
    cache = make(root, "workspace/tasks/x/app/node_modules/payload", "saved")
    links.append(links[0])
    with gate.open("wb") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = supervised(root, "apply", worktrees=links)
        assert report["blocked"] == [dict(kind="finished_task_cache", cause="in_use", count=1, bytes=5)]
        assert cache.read_text() == "saved"
    for changes in [dict(revision="0"*40), dict(adopted=True), dict(name="acme/other")]:
        marker.write_text(json.dumps(dict(record, **changes)))
        assert supervised(root, "apply", worktrees=links)["freed_bytes"] == 0
    marker.write_text(json.dumps(record))
    lock = repo / ".git/index.lock"
    lock.touch()
    assert supervised(root, "apply", worktrees=links)["freed_bytes"] == 0
    assert lock.exists() and cache.read_text() == "saved"
    lock.unlink()
    assert supervised(root, "apply", worktrees=links)["freed_bytes"] == 5
    assert not cache.exists() and (repo / ".git/HEAD").is_file()
    print("managed task caches wait for both repository gates and verified local ownership")


def git_cases(root):
    prep(root)
    fixture = root / "disk-fixture"
    env = dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_ALLOW_PROTOCOL="file",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Synthetic", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Synthetic", GIT_COMMITTER_EMAIL="fixture@example.invalid")

    def git(where, *args):
        command = subprocess.run(["git", *args], cwd=where, env=env,
                                 capture_output=True, timeout=10)
        if command.returncode:
            raise AssertionError(f"local Git fixture {args[0]} failed")
        return command.stdout

    for name in ("source", "tracked"):
        origin = fixture / "origins" / name
        origin.mkdir(parents=True)
        git(origin, "init", "-q", "-b", "main")
        for file in ("tracked", "package.json", "package-lock.json"):
            (origin / file).write_text("{}")
        if name == "tracked":
            (origin / "node_modules").mkdir()
            (origin / "node_modules" / "source").write_text("owned")
            git(origin, "add", "node_modules/source")
        (origin / ".gitignore").write_text("node_modules/\n.next/\nprivate-output\n")
        git(origin, "add", ".")
        git(origin, "commit", "-qm", "seed")

    def checkout(path, source="source"):
        dest = fixture / "workspace" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        git(root, "clone", "-q", "--no-local", str(fixture / "origins" / source), str(dest))
        return dest

    kept = []
    for name in ("changed", "stash", "unpushed", "ignored", "other", "hidden", "lock", "borrowed"):
        checkout_path = checkout(f"bot-{name}.data/repo")
        kept.append(checkout_path)
        if name in ("changed", "stash", "unpushed"):
            (checkout_path / "tracked").write_text("new")
        if name == "stash":
            git(checkout_path, "stash", "push", "-q")
        elif name == "unpushed":
            git(checkout_path, "switch", "-qc", "different")
            git(checkout_path, "commit", "-qam", "private history")
            git(checkout_path, "switch", "-q", "main")
        elif name == "ignored":
            (checkout_path / "private-output").write_text("kept")
        elif name == "other":
            git(checkout_path, "remote", "set-url", "origin", "../unverified")
        elif name == "hidden":
            git(checkout_path, "update-index", "--assume-unchanged", "tracked")
            (checkout_path / "tracked").write_text("hidden")
        elif name == "lock":
            (checkout_path / ".git" / "index.lock").touch()
        elif name == "borrowed":
            (checkout_path / ".git" / "objects" / "info" / "alternates").touch()
    clean = checkout("bot-published.data/repo")
    stale = checkout("bot-stale.data/repo")
    bare = checkout("bot-bare.data/repo")
    git(root, "clone", "-q", "--bare", "--no-local", str(fixture / "origins/source"), str(bare.parent / "sibling"))
    late = checkout("bot-late.data/repo")
    editing = checkout("bot-editing.data/repo")
    assigned = checkout("bot-here.data/repo")
    task = checkout("tasks/x/clean")
    dirty = checkout("tasks/x/dirty")
    tracked = checkout("tasks/x/tracked", "tracked")
    for repo in (task, dirty, tracked):
        (repo / "node_modules").mkdir(exist_ok=True)
        (repo / "node_modules" / "artifact").write_text("derived")
    (dirty / "tracked").write_text("uncommitted")
    generated = checkout("bot-migrated.data/project")
    (generated / ".next").mkdir()
    for name in ("BUILD_ID", "build-manifest.json"):
        (generated / ".next" / name).write_text("generated")
    shared = checkout("bot-shared.data/project")
    (shared / "node_modules").mkdir()
    (shared / "node_modules" / ".package-lock.json").write_text("{}")
    consumer = fixture / "home" / "bot-consumer.data"
    consumer.mkdir(parents=True)
    (consumer / "dependency").symlink_to(shared / "node_modules", target_is_directory=True)
    stamp = NOW - 3 * DAY
    for entry in (fixture / "workspace").rglob("*"):
        if ".git" not in entry.parts:
            os.utime(entry, (stamp, stamp))
    # Independently reproduce clean porcelain output with changed bytes
    # before either pass. Only this generated clone uses reduced stat checks.
    git(stale, "config", "core.trustctime", "false")
    git(stale, "config", "core.checkStat", "minimal")
    git(stale, "update-index", "--refresh")
    assert git(stale, "status", "--porcelain", "-z") == b""
    old = (stale / "tracked").stat()
    (stale / "tracked").write_text("!!")
    os.utime(stale / "tracked", ns=(old.st_atime_ns, old.st_mtime_ns))
    fresh = git(stale, "status", "--porcelain", "-z")
    print("disk reduced-stat fixture after overwrite",
          {b"": "clean", b" M tracked\0": "edited"}.get(fresh, "unexpected"), flush=True)
    assert fresh == b""
    assert git(stale, "hash-object", "--no-filters", "--", "tracked") != git(stale, "rev-parse", ":tracked")
    migrated_report = supervised(root, "migrated")
    assert migrated_report["freed_bytes"] > 0 and not (generated / ".next").exists()
    assert (shared / "node_modules").is_dir()
    report = supervised(root, "apply", late=True)
    assert report["freed_bytes"] > 0 and not clean.exists()
    assert (late / ".git" / "index.lock").is_file()
    assert (editing / "tracked").read_text() == "!!"
    assert (stale / "tracked").read_text() == "!!"
    assert bare.exists() and (bare.parent / "sibling" / "HEAD").is_file()
    assert (consumer / "dependency" / ".package-lock.json").read_text() == "{}"
    assert (task / "tracked").is_file() and not (task / "node_modules").exists()
    assert (dirty / "node_modules" / "artifact").is_file()
    assert (tracked / "node_modules" / "source").read_text() == "owned"
    assert assigned.is_dir() and all(repo.is_dir() for repo in kept)
    print("disk cleanup verifies local history, index, locks, ignored data, assignment and generated caches")


for case in [protected_names, package_records, managed_base, git_cases]:
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        case(Path(directory))
