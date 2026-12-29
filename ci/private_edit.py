"""Controlled follow-up. One restored worker-local cache, never exported."""
import json
import os
from pathlib import Path
import sys

from stamp import build_id
from study import bazel, cache, dest, failures, flags, inspect, phase, repo, round_id, seed, store

mode = os.environ["EDIT_MODE"]
assert __debug__ and cache == "warm" and mode in {"debug", "optimized"}
os.environ["MEASURE_FLAVOR"] = "private-edit"
target, binary = (("//:runner", "bazel-bin/runner") if mode == "debug"
                  else ("//:optimized", "bazel-bin/runner.optimized"))
disk = store / mode
assert disk.is_dir() and not disk.is_symlink() and store.resolve() == Path(os.environ["RUNNER_TEMP"]) / "study-cache"
# The cache action extracts one private writable copy on a fresh hosted VM.
# Never add a save action. Refuse a second edit on this working copy.
with (disk / ".editing").open("x") as lock:
    lock.write(mode)
source = Path("src/main.rt")
original = source.read_text()
stamp = Path("source_id.bzl")
initial = stamp.read_bytes()
line = '"--release" => println!("dev")'
assert original.count(line) == 1
base = build_id()
command = [*bazel, "build", *flags, repo, f"--disk_cache={disk}", target]
summary = dict(app_revision=os.environ["APP_REVISION"], revision=os.environ["GITHUB_SHA"],
               run=os.environ["GITHUB_RUN_ID"], round=round_id, mode=mode, seed=seed,
               seed_run=os.environ["SEED_RUN"], target=target, flags=flags, failures=failures,
               binaries=[], disk_cache="same private restore for all three commands")


def check(step, expected):
    if not phase(step, *command):
        raise RuntimeError(step)
    with (dest / f"{step}-release.txt").open("w") as out:
        assert phase(step + "-release", binary, "--release", stdout=out)
    assert (dest / f"{step}-release.txt").read_text().strip() == expected
    executable = inspect(binary, step)
    assert executable["build_id"] == build_id()
    summary["binaries"].append(executable)
    return executable


try:
    assert phase("fetch", *bazel, "fetch", repo, target)
    first = check("original", "dev")
    assert check("noop", "dev")["sha256"] == first["sha256"]
    source.write_text(original.replace(line, line.replace('"dev"', '"dev-probe"')))
    assert phase("edit-stamp", sys.executable, "ci/stamp.py")
    edited = check("edited", "dev-probe")
    assert edited["build_id"] != base and edited["sha256"] != first["sha256"]
    summary["verified"] = True
finally:
    source.write_text(original)
    restored = phase("restore-stamp", sys.executable, "ci/stamp.py")
    summary["restored"] = restored and stamp.read_bytes() == initial and build_id() == base
    (dest / "private-edit.json").write_text(json.dumps(summary, indent=2) + "\n")
    assert summary["restored"]
