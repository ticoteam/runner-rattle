"""Only generated fixture names and files are used, including protected names."""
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


for scenario in [decide, ordinary, recheck, daily, migrated]:
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        scenario(Path(temp))
