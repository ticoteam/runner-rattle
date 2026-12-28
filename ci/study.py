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
else:
    assert not store.exists()
store.mkdir(exist_ok=True)
repo = f"--repository_cache={store}/repo"
flags = ["--jobs=3", "--sandbox_default_allow_network=false"]
bazel = ["bazel", "--batch"]
os.environ["MEASURE_FLAVOR"] = "checked-study"


def phase(label, *args, stdout=None):
    status = run(label, list(args), stdout=stdout)
    if status:
        raise SystemExit(status)


def build(label, group, target):
    phase(label, *bazel, "build", *flags, repo, f"--disk_cache={store}/{group}", target)


def inspect(path, mode):
    binary = Path(path)
    return dict(mode=mode, size=binary.stat().st_size,
                build_id=subprocess.check_output([path, "--build-id"], text=True).strip(),
                sha256=hashlib.file_digest(binary.open("rb"), "sha256").hexdigest())


def clean(group):
    phase(f"clean-before-{group}", *bazel, "clean")


def behavior_edit(expected):
    file = Path("src/main.rt")
    contents = file.read_text()
    target = '"--release" => println!("dev")'
    assert contents.count(target) == 1
    try:
        file.write_text(contents.replace(target, target.replace('"dev"', '"dev-probe"')))
        phase("edit-stamp", sys.executable, "ci/stamp.py")
        # No warm worker can reuse a previous round's edited variant.
        phase("incremental-edit", *bazel, "build", *flags, repo, "//:runner")
        assert subprocess.check_output(["bazel-bin/runner", "--release"]).strip() == b"dev-probe"
        assert inspect("bazel-bin/runner", "edited")["build_id"] != expected
    finally:
        file.write_text(contents)
        phase("restore-stamp", sys.executable, "ci/stamp.py")


def profile():
    phase("compile-reaper", "bash", "ci/reaper.sh")
    phase("fetch", *bazel, "fetch", repo, "//:runner_test", "//:optimized")
    build("clean-debug", "debug", "//:runner")
    debug = inspect("bazel-bin/runner", "debug")
    build("noop", "debug", "//:runner")
    phase("unit", *bazel, "test", *flags, repo, f"--disk_cache={store}/debug",
          "--nocache_test_results", "--test_output=errors", "//:runner_test")
    phase("suite", "bash", "ci/test.sh", "bazel-bin/runner", "reference")
    behavior_edit(debug["build_id"])
    clean("proofs")
    build("proofs", "proofs", "//:runner.tests")
    clean("optimized")
    build("clean-optimized", "optimized", "//:optimized")
    opt = inspect("bazel-bin/runner.optimized", "optimized")
    assert debug["build_id"] == opt["build_id"]
    phase("optimized-suite", "bash", "ci/test.sh", "bazel-bin/runner.optimized", "reference")
    return [debug, opt]


def runtime():
    phase("compile-reaper", "bash", "ci/reaper.sh")
    build("runtime-build", "runtime", "//:optimized")
    path = "bazel-bin/runner.optimized"
    phase("runtime-suite", "bash", "ci/test.sh", path, "reference")
    data = inspect(path, "optimized")
    with (dest / "pacer.jsonl").open("w") as out:
        phase("modeled", "bash", "tests/delivery/run.sh", path, "both", "5", stdout=out)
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
    return [data]


compiler = Path("toolchain/rattle/build/rattle")
summary = dict(kind=cache, round=round_id, revision=os.environ["GITHUB_SHA"],
               run=os.environ["GITHUB_RUN_ID"], system=platform.machine(), jobs=3,
               compiler_revision=subprocess.check_output(["git", "-C", "toolchain", "rev-parse", "HEAD"],
                                                         text=True).strip(),
               compiler_sha256=hashlib.file_digest(compiler.open("rb"), "sha256").hexdigest(),
               bazel=Path(".bazelversion").read_text().strip(), flags=flags,
               started_ns=time.time_ns(), binaries=[])
try:
    summary["binaries"] = runtime() if cache == "runtime" else profile()
finally:
    summary.update(finished_ns=time.time_ns())
    (dest / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
