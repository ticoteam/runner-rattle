"""Separate optimized edit follow-up. Use the frozen study's read-only seed."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from stamp import build_id
from study import bazel, build, cache, dest, failures, flags, inspect, phase, repo, round_id, seed

assert cache == "warm"
os.environ["MEASURE_FLAVOR"] = "optimized-edit"
binary = "bazel-bin/runner.optimized"
source = Path("src/main.rt")
original = source.read_text()
target = '"--release" => println!("dev")'
summary = dict(started_ns=time.time_ns(), seed=seed, seed_run=os.environ["SEED_RUN"], sample=round_id,
               run=os.environ["GITHUB_RUN_ID"], revision=os.environ["GITHUB_SHA"],
               app_revision=os.environ["APP_REVISION"], flags=flags, failures=failures, binaries=[])


def verify(mode, expected):
    executable = inspect(binary, mode)
    summary["binaries"].append(executable)
    with (dest / f"{mode}.txt").open("w") as out:
        assert phase(f"release-{mode}", binary, "--release", stdout=out)
    assert (dest / f"{mode}.txt").read_text().strip() == expected
    assert executable["build_id"] == build_id()
    return executable


try:
    assert original.count(target) == 1
    phase("fetch-optimized", *bazel, "fetch", repo, "//:optimized")
    if not build("restore-optimized", "optimized", "//:optimized"):
        raise SystemExit("Could not establish optimized baseline")
    before = verify("baseline", "dev")
    if build("noop-optimized", "optimized", "//:optimized"):
        same = verify("noop", "dev")
        assert before["sha256"] == same["sha256"]
    source.write_text(original.replace(target, target.replace('"dev"', '"dev-probe"')))
    assert phase("edit-stamp-optimized", sys.executable, "ci/stamp.py")
    # No shared action cache for the edit. Each independent VM retains its
    # own Bazel output base from the preceding no-op.
    if phase("incremental-optimized", *bazel, "build", *flags, repo, "//:optimized"):
        after = verify("edited", "dev-probe")
        assert before["build_id"] != after["build_id"] and before["sha256"] != after["sha256"]
    if failures:
        raise SystemExit("Optimized follow-up contained failures")
    summary["verified"] = True
finally:
    source.write_text(original)
    restored = phase("restore-stamp-optimized", sys.executable, "ci/stamp.py")
    summary.update(finished_ns=time.time_ns(), restored=restored)
    (dest / "optimized.json").write_text(json.dumps(summary, indent=2) + "\n")
    if not restored:
        raise SystemExit("Optimized fingerprint restoration failed")
