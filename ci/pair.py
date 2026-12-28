"""One stage of a private, sequential cold/warm measurement on a disposable worker."""
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
import time

from resources import run
from stamp import build_id

APP = "28ceb1fbf56ce0d7c81d02e3a0d8809264ecbe9f"
REF = "c4cf6bd11319fd042c6d2156ad8bdc991ba35327"
TOOL = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
COMPILER = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
STAGES = ("debug", "unit", "tests", "edit", "proof", "optimized", "validation", "opt-edit")
FLAGS = ["--jobs=3", "--sandbox_default_allow_network=false"]
TARGETS = {"debug": ("//:runner", "bazel-bin/runner"),
           "optimized": ("//:optimized", "bazel-bin/runner.optimized")}
env = os.environ
if not __debug__ or env.get("GITHUB_ACTIONS") != "true":
    raise SystemExit("Use a trusted Linux measurement job with assertions enabled")
assert platform.system() == "Linux" and platform.machine() == "x86_64"
assert env["GITHUB_REPOSITORY"] == "ticoteam/runner-rattle"
assert env["GITHUB_REF"] == "refs/heads/mchusma/runner-rattle"
assert env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "mchusma"
assert env["APP_REVISION"] == APP and env.get("DIALECT_LANE", "all") == "all"
leg, number, stage = env["CACHE_STATE"], int(env["STUDY_ROUND"]), sys.argv[1]
assert leg in ("cold", "warm") and 1 <= number <= 5
assert stage in STAGES or (leg == "cold" and stage == "transfer")
env["MEASURE_FLAVOR"] = "paired-" + leg
base = Path(env["RUNNER_TEMP"]) / f"pair-{number}"
root, warm = base / leg, base / "warm"
disk = root / "actions"
results = Path("measurements")
results.mkdir(exist_ok=True)
bazel = ["bazel", "--batch", f"--output_user_root={root}/output"]
repository = f"--repository_cache={root}/repo"
record = results / "pair.json"
identity = dict(app_revision=APP, revision=env["GITHUB_SHA"], run=env["GITHUB_RUN_ID"],
                attempt=env["GITHUB_RUN_ATTEMPT"], round=number, cache=leg, compiler=COMPILER,
                toolchain=TOOL, reference=REF, flags=FLAGS, bazel=Path(".bazelversion").read_text().strip())


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def git(folder, *args):
    return subprocess.check_output(["git", "-C", folder, *args], text=True).strip()


def check_source():
    assert git(".", "rev-parse", "HEAD") == APP
    assert git("reference", "rev-parse", "HEAD") == REF
    assert git("toolchain", "rev-parse", "HEAD") == TOOL
    assert git(Path(__file__).resolve().parent, "rev-parse", "HEAD") == env["GITHUB_SHA"]
    assert not git(".", "status", "--porcelain", "--untracked-files=no")
    assert digest("toolchain/rattle/build/rattle") == COMPILER


def command(name, args, stdout=None):
    status = run(name, args, stdout=stdout)
    if status:
        raise SystemExit(status)


def arguments(mode):
    return [*bazel, "build", *FLAGS, repository, f"--disk_cache={disk / mode}", TARGETS[mode][0]]


def inspect(mode, label, expected):
    binary = TARGETS[mode][1]
    step = mode + "-" + label
    for flag, want in [("release", expected), ("build-id", build_id())]:
        dest = results / f"{step}-{flag}.txt"
        with dest.open("w") as out:
            command(f"{step}-{flag}", [binary, "--" + flag], stdout=out)
        assert dest.read_text().strip() == want
    return dict(stamp=build_id(), release=expected, sha256=digest(binary), size=Path(binary).stat().st_size)


def original(mode):
    cmd = arguments(mode)
    command(mode, cmd)
    first = inspect(mode, "original", "dev")
    assert first["stamp"] == data["source_id"]
    if leg == "warm":
        assert first == baseline["builds"][mode]["original"]
    command(mode + "-noop", cmd)
    second = inspect(mode, "noop", "dev")
    assert second == first
    data["builds"][mode] = dict(original=first, noop=second)


def stamp(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Cache entry is not a regular file")
    # A read can refresh a disk-cache entry's mtime. Verify bytes instead.
    return [info.st_dev, info.st_ino, info.st_size, digest(path)]


def manifest(mode):
    # Save names and identity outside the collected evidence directory. The
    # disk cache stores immutable CAS blobs and action records. Only allow
    # these two namespaces. Exclude temporary files and cache locks.
    began = time.monotonic()
    folder = disk / mode
    entries = {}
    for kind in ("ac", "cas"):
        part = folder / kind
        assert part.is_dir() and not part.is_symlink()
        for path in part.rglob("*"):
            assert not path.is_symlink()
            if path.is_file():
                entries[path.relative_to(folder).as_posix()] = stamp(path)
        assert any(key.startswith(kind + "/") for key in entries)
    with (base / (mode + ".json")).open("x") as out:
        json.dump(entries, out)
    data["elapsed_s"][mode + "-manifest"] = time.monotonic() - began
    return len(entries)


def edit(mode):
    source = Path("src/main.rt")
    old = source.read_bytes()
    line = b'"--release" => println!("dev")'
    assert old.count(line) == 1
    token = f"dev-probe-{number}-{leg}-{mode}"
    previous = data["builds"][mode]
    if leg == "cold":
        previous["seed_entries"] = manifest(mode)
    assert inspect(mode, "before-edit", "dev") == previous["original"]
    original_stamp = Path("source_id.bzl").read_bytes()
    try:
        source.write_bytes(old.replace(line, line.replace(b'"dev"', b'"' + token.encode() + b'"')))
        command(mode + "-stamp", [sys.executable, "ci/stamp.py"])
        command(mode + "-edit", arguments(mode))
        changed = inspect(mode, "edited", token)
        for field in ("stamp", "sha256"):
            assert changed[field] != previous["original"][field]
            if leg == "warm":
                assert changed[field] != baseline["builds"][mode]["edited"][field]
        previous["edited"] = changed
    finally:
        source.write_bytes(old)
        command(mode + "-restore", [sys.executable, "ci/stamp.py"])
        assert Path("source_id.bzl").read_bytes() == original_stamp
        assert build_id() == data["source_id"]


def transfer():
    # Same worker, separate working directory, fresh output tree and cache.
    # Move, do not duplicate, the multi-GiB seed. Nothing is uploaded.
    assert not warm.exists()
    warm.mkdir(mode=0o700)
    began = time.monotonic()
    stats = {}
    for mode in ("debug", "proofs", "optimized"):
        source = disk / mode
        entries = json.loads((base / (mode + ".json")).read_text())
        total = 0
        for name, before in entries.items():
            assert name.startswith(("ac/", "cas/")) and ".." not in Path(name).parts
            path = source / name
            assert path.resolve() == path and stamp(path) == before
            dest = warm / "actions" / mode / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            path.rename(dest)
            total += before[2]
        stats[mode] = dict(bytes=total, entries=len(entries))
    (root / "repo").rename(warm / "repo")
    data["elapsed_s"]["verified-cache-move"] = time.monotonic() - began
    data["transfer"] = stats
    cold = Path.cwd()
    destination = warm / "src"
    command("warm-checkout", ["git", "worktree", "add", "--detach", str(destination), APP])
    for name in ("toolchain", "reference"):
        (destination / name).symlink_to(cold / name, target_is_directory=True)
    assert not (warm / "output").exists()


def perform():
    if stage == "debug":
        command("source-stamp", [sys.executable, "ci/stamp.py"])
        command("compile-reaper", ["bash", "ci/reaper.sh"])
        command("fetch", [*bazel, "fetch", repository, "//:runner_test", "//:optimized"])
        original("debug")
    elif stage == "unit":
        command("unit", [*bazel, "test", *FLAGS, repository, f"--disk_cache={disk / 'debug'}",
                         "--nocache_test_results", "--test_output=errors", "//:runner_test"])
    elif stage in ("tests", "validation"):
        mode = "debug" if stage == "tests" else "optimized"
        assert inspect(mode, "suite", "dev") == data["builds"][mode]["original"]
        command(mode + "-suite", ["bash", "ci/test.sh", TARGETS[mode][1], "reference"])
    elif stage in ("edit", "opt-edit"):
        edit("debug" if stage == "edit" else "optimized")
    elif stage == "proof":
        command("clean-before-proofs", [*bazel, "clean"])
        command("proofs", [*bazel, "build", *FLAGS, repository, f"--disk_cache={disk / 'proofs'}",
                           "//:runner.tests"])
        if leg == "cold":
            data["proof_seed_entries"] = manifest("proofs")
    elif stage == "optimized":
        command("clean-before-optimized", [*bazel, "clean"])
        original("optimized")
    elif stage == "transfer":
        transfer()


check_source()
if leg == "warm":
    assert Path.cwd() == warm / "src"
    baseline = json.loads((base / "baseline.json").read_text())
    assert baseline["identity"] == dict(identity, cache="cold")
    assert baseline["stages"] == [*STAGES, "transfer"]
    assert build_id() == baseline["source_id"]
if stage == "debug":
    assert not record.exists()
    if leg == "cold":
        root.mkdir(parents=True, exist_ok=False)
    assert not (root / "output").exists()
    data = dict(identity=identity, source_id=build_id(), builds={}, stages=[], elapsed_s={})
else:
    data = json.loads(record.read_text())
    assert data["identity"] == identity and data["source_id"] == build_id()
assert [*STAGES, "transfer"][len(data["stages"])] == stage
start = time.monotonic()
try:
    perform()
    check_source()
    data["stages"].append(stage)
finally:
    data["elapsed_s"][stage] = time.monotonic() - start
    record.write_text(json.dumps(data, indent=2) + "\n")
if stage == "transfer":
    (base / "baseline.json").write_bytes(record.read_bytes())
