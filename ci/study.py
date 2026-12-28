"""Checked performance study, on a trusted hosted runner with an exact compiler cache."""
from pathlib import Path
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from resources import run

assert __debug__ and os.environ.get("GITHUB_ACTIONS") == "true"
assert platform.machine() == "x86_64" and platform.system() == "Linux"
cache = os.environ["CACHE_STATE"]
round_id = int(os.environ["STUDY_ROUND"])
assert cache in ("cold", "warm", "runtime") and round_id in range(1, 6)
dest = Path("measurements")
dest.mkdir(exist_ok=True)
store = Path(os.environ["RUNNER_TEMP"]) / "study-cache"
if cache == "warm":
    assert (store / "debug").is_dir() and (store / "proofs").is_dir()
    assert (store / "optimized").is_dir()
    seed = int((store / "seed").read_text())
    assert seed in range(1, 6)
else:
    assert not store.exists()
store.mkdir(exist_ok=True)
if cache == "cold":
    (store / "seed").write_text(str(round_id))
repo = f"--repository_cache={store}/repo"
flags = ["--jobs=3", "--sandbox_default_allow_network=false"]
bazel = ["bazel", "--batch"]
os.environ["MEASURE_FLAVOR"] = "checked-study"
failures = []
binaries = []


def phase(label, *args, stdout=None):
    status = run(label, list(args), stdout=stdout)
    if status:
        failures.append(dict(phase=label, status=status, round=int(os.environ["STUDY_ROUND"])))
    return status == 0


def build(label, group, target):
    return phase(label, *bazel, "build", *flags, repo, f"--disk_cache={store}/{group}", target)


def inspect(path, mode):
    binary = Path(path)
    return dict(mode=mode, size=binary.stat().st_size,
                build_id=subprocess.check_output([path, "--build-id"], text=True).strip(),
                sha256=hashlib.file_digest(binary.open("rb"), "sha256").hexdigest())


def clean(group):
    return phase(f"clean-before-{group}", *bazel, "clean")


def behavior_edit(expected):
    file = Path("src/main.rt")
    contents = file.read_text()
    target = '"--release" => println!("dev")'
    assert contents.count(target) == 1
    try:
        file.write_text(contents.replace(target, target.replace('"dev"', '"dev-probe"')))
        if not phase("edit-stamp", sys.executable, "ci/stamp.py"):
            return
        # No warm worker can reuse a previous round's edited variant.
        if phase("incremental-edit", *bazel, "build", *flags, repo, "//:runner"):
            assert subprocess.check_output(["bazel-bin/runner", "--release"]).strip() == b"dev-probe"
            assert inspect("bazel-bin/runner", "edited")["build_id"] != expected
    finally:
        file.write_text(contents)
        if not phase("restore-stamp", sys.executable, "ci/stamp.py"):
            raise RuntimeError("Cannot restore the baseline fingerprint")


def profile():
    reaper = phase("compile-reaper", "bash", "ci/reaper.sh")
    phase("fetch", *bazel, "fetch", repo, "//:runner_test", "//:optimized")
    debug = build("clean-debug", "debug", "//:runner")
    if debug:
        binaries.append(inspect("bazel-bin/runner", "debug"))
        build("noop", "debug", "//:runner")
    phase("unit", *bazel, "test", *flags, repo, f"--disk_cache={store}/debug",
          "--nocache_test_results", "--test_output=errors", "//:runner_test")
    if debug:
        if reaper:
            phase("suite", "bash", "ci/test.sh", "bazel-bin/runner", "reference")
        try:
            behavior_edit(binaries[0]["build_id"])
        except (AssertionError, subprocess.CalledProcessError):
            failures.append(dict(phase="verify-behavior-edit", round=round_id))
    if clean("proofs"):
        build("proofs", "proofs", "//:runner.tests")
    if clean("optimized") and build("clean-optimized", "optimized", "//:optimized"):
        binaries.append(inspect("bazel-bin/runner.optimized", "optimized"))
        if reaper:
            phase("optimized-suite", "bash", "ci/test.sh", "bazel-bin/runner.optimized", "reference")
        if debug and binaries[0]["build_id"] != binaries[1]["build_id"]:
            failures.append(dict(phase="source-fingerprint", round=round_id))


def runtime():
    reaper = phase("compile-reaper", "bash", "ci/reaper.sh")
    if not build("runtime-build", "runtime", "//:optimized"):
        return
    path = "bazel-bin/runner.optimized"
    binaries.append(inspect(path, "optimized"))
    if reaper:
        phase("runtime-suite", "bash", "ci/test.sh", path, "reference")
    with (dest / "pacer.jsonl").open("w") as out:
        phase("modeled", "bash", "tests/delivery/run.sh", path, "both", "5", stdout=out)
    if not reaper:
        return
    for n in range(1, 6):
        os.environ["STUDY_ROUND"] = str(n)
        for size in (1, 10, 30):
            phase(f"overlap-{size}", sys.executable, "ci/overlap.py", path, str(size), str(n))
        for size in (1, 10, 30, 0):
            policies = ["adaptive", "fixed"] if size else ["adaptive"]
            if n % 2 == 0:
                policies.reverse()
            for policy in policies:
                phase(f"http-{size}-{policy}" if size else "idle", sys.executable, "ci/paced.py",
                      path, str(size), policy, str(n))


if __name__ == "__main__":
    compiler = Path("toolchain/rattle/build/rattle")
    summary = dict(kind=cache, round=round_id, revision=os.environ["GITHUB_SHA"],
                   app_revision=os.environ["APP_REVISION"], seed=seed if cache == "warm" else None,
                   run=os.environ["GITHUB_RUN_ID"], system=platform.machine(), jobs=3,
                   compiler_revision=subprocess.check_output(["git", "-C", "toolchain", "rev-parse", "HEAD"],
                                                             text=True).strip(),
                   compiler_sha256=hashlib.file_digest(compiler.open("rb"), "sha256").hexdigest(),
                   bazel=Path(".bazelversion").read_text().strip(), flags=flags,
                   started_ns=time.time_ns(), binaries=binaries, failures=failures)
    try:
        if cache == "runtime":
            runtime()
        else:
            profile()
        if failures:
            raise SystemExit("Study phases failed. Retaining partial measurements.")
    finally:
        summary.update(finished_ns=time.time_ns())
        (dest / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
