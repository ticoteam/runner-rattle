"""Two independent Actions workers, each running proofs then unit in one disposable checkout.

From frozen app root after exact compiler and stdlib restore and checked.sh std:
    python3 driver/diagnostics/unit_pressure.py {default,large} {proofs,unit}
Upload measurements after each invocation. Never save these workers' action caches.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

APP = "28ceb1fbf56ce0d7c81d02e3a0d8809264ecbe9f"
STAMP = "a9d4b85e197c50db"
TOOLCHAIN = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
COMPILER = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
OUT = Path("measurements")
BUILD = Path("BUILD.bazel")
SETTINGS = OUT / "unit-setting.json"


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def prepare(arm, stage):
    env = os.environ
    require(env.get("GITHUB_ACTIONS") == "true" and platform.system() == "Linux"
            and platform.machine() == "x86_64" and env.get("GITHUB_EVENT_NAME") in ("push", "workflow_dispatch")
            and env.get("GITHUB_REPOSITORY") == "ticoteam/runner-rattle"
            and env.get("GITHUB_REF") == "refs/heads/mchusma/runner-rattle"
            and env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == "mchusma",
            "expected trusted branch and actors on a disposable Linux x64 worker")
    driver = Path(__file__).resolve().parents[1]
    require(output("git", "rev-parse", "HEAD") == APP
            and output("git", "-C", driver, "rev-parse", "HEAD") == env["GITHUB_SHA"]
            and output("git", "-C", "toolchain", "rev-parse", "HEAD") == TOOLCHAIN, "checkout mismatch")
    with open("toolchain/rattle/build/rattle", "rb") as compiler:
        require(hashlib.file_digest(compiler, "sha256").hexdigest() == COMPILER, "compiler mismatch")
    cache = Path(env["RUNNER_TEMP"]) / "stdlib-actions"
    require(env.get("CACHE_STATE") == "stdlib-restored" and (cache / "ac").is_dir(), "require stdlib restore")
    env.update(APP_REVISION=APP, MEASURE_FLAVOR="unit-diagnostic-" + arm)
    flags = ["--jobs=3", "--sandbox_default_allow_network=false", "--disk_cache=" + str(cache)]
    baseline = output("git", "show", "HEAD:BUILD.bazel") + "\n"
    marker = 'rattle_binary(\n    name = "runner",\n'
    require(baseline.count(marker) == 1, "ambiguous runner declaration")
    expected = baseline.replace(marker, marker + "    large = True,\n") if arm == "large" else baseline
    require(output("git", "diff", "--name-only", "HEAD", "--", ".", ":(exclude)BUILD.bazel") == "",
            "unexpected source edits")
    if stage == "proofs":
        require(not SETTINGS.exists() and BUILD.read_text() == baseline
                and output(sys.executable, "ci/stamp.py") == STAMP, "expected fresh frozen inputs")
        if arm == "large":
            BUILD.write_text(expected)
    require(BUILD.read_text() == expected, "unexpected build definition")
    stamp = output(sys.executable, "ci/stamp.py")
    require((stamp == STAMP) == (arm == "default"), "unexpected source fingerprint")
    return flags, dict(arm=arm, app=APP, stamp=stamp, frozen_stamp=STAMP, compiler=COMPILER,
                       toolchain=TOOLCHAIN, driver=env["GITHUB_SHA"], run=env["GITHUB_RUN_ID"],
                       attempt=env["GITHUB_RUN_ATTEMPT"], cache=env["CACHE_STATE"], jobs=3)


def actions(flags, arm):
    # The pinned non-library rule reserves 80 percent of its 4400 or 12500 MB estimate.
    threads, reservation = (4, 10000) if arm == "large" else (12, 3520)
    query = 'mnemonic("RattleTheorem", deps(//:runner_test) + //:runner.tests)'
    raw = subprocess.check_output(["bazel", "--batch", "aquery", *flags, query,
                                   "--output=jsonproto", "--include_commandline"], timeout=240)
    rows = []
    wanted = {"runner.tests.theorem", "runner.tests.linked-theorem"}
    for action in json.loads(raw)["actions"]:
        args = action["arguments"]
        name = Path(args[args.index("--output") + 1]).name
        if name not in wanted:
            continue
        actual = int(args[args.index("--threads") + 1])
        require(actual == threads, "unexpected theorem thread count")
        keys = [entry["key"] for entry in action.get("executionInfo", [])]
        memory = [int(k.rsplit(":", 1)[1]) for k in keys if k.startswith("resources:memory:")]
        require(not memory or memory == [reservation], "unexpected theorem reservation")
        rows.append(dict(output=name, threads=actual, rule_reservation_mb=reservation,
                         graph_reservation_mb=memory[0] if memory else None))
    require({row["output"] for row in rows} == wanted, "missing test theorem or linked theorem")
    return rows


def counters(path, names):
    return {key.rstrip(":"): int(value) for key, value, *_ in
            (line.split() for line in Path(path).read_text().splitlines()) if key.rstrip(":") in names}


def pressure(start, root):
    row = dict(elapsed_s=round(time.monotonic() - start, 3), timestamp_ns=time.time_ns(),
               host_kib=counters("/proc/meminfo", {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}),
               host_pages=counters("/proc/vmstat", {"pswpin", "pswpout", "oom_kill", "pgmajfault"}))
    psi = Path("/proc/pressure/memory")
    if psi.exists():
        row["host_memory_pressure_us"] = {line.split()[0]: int(line.split("total=")[1])
                                          for line in psi.read_text().splitlines()}
    # Include only compiler descendants of this phase. Never export command lines or paths.
    processes = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            name, stat = path.read_text(errors="replace").rsplit(")", 1)
            fields = stat.split()
            processes[int(path.parent.name)] = (int(fields[1]), name.split("(", 1)[1], fields)
        except (OSError, IndexError, ValueError):
            continue
    family = {root}
    while children := {pid for pid, (parent, _, _) in processes.items() if parent in family} - family:
        family.update(children)
    row["compilers"] = [dict(threads=int(data[17]), rss_kib=int(data[21]) * os.sysconf("SC_PAGE_SIZE") // 1024)
                        for pid, (_, name, data) in processes.items() if pid in family and name.startswith("rattle")]
    return row


def measure(stage, flags):
    command = (["build", *flags, "//:runner.tests"] if stage == "proofs" else
               ["test", *flags, "--nocache_test_results", "--test_output=errors", "//:runner_test"])
    start = time.monotonic()
    with (OUT / (stage + "-pressure.jsonl")).open("x") as stream:
        def record(row):
            line = json.dumps(row, sort_keys=True)
            print(line, file=stream, flush=True)
            print(stage, line, flush=True)

        with subprocess.Popen([sys.executable, "ci/resources.py", stage, "timeout", "--kill-after=30s",
                               "1800s", "bazel", "--batch", *command]) as process:
            while True:
                try:
                    record(pressure(start, process.pid))
                except (OSError, ValueError, IndexError) as error:
                    record(dict(unavailable=type(error).__name__))
                try:
                    status = process.wait(timeout=15)
                    break
                except subprocess.TimeoutExpired:
                    pass
            record(dict(exit_code=status, elapsed_s=round(time.monotonic() - start, 3)))
    if status:
        raise SystemExit(status if status > 0 else 128 - status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("default", "large"))
    parser.add_argument("stage", choices=("proofs", "unit"))
    args = parser.parse_args()
    flags, identity = prepare(args.arm, args.stage)
    OUT.mkdir(exist_ok=True)
    if args.stage == "proofs":
        settings = dict(identity=identity, theorems=actions(flags, args.arm))
        SETTINGS.write_text(json.dumps(settings, sort_keys=True) + "\n")
        print(SETTINGS.read_text(), flush=True)
    else:
        require(json.loads(SETTINGS.read_text())["identity"] == identity, "worker inputs changed")
        receipt = json.loads((OUT / "proofs-pressure.jsonl").read_text().splitlines()[-1])
        require(receipt.get("exit_code") == 0 and Path("bazel-bin/runner.tests.rtb").stat().st_size,
                "expected successful proof stage")
    measure(args.stage, flags)
    target = "bazel-bin/runner.tests.rtb" if args.stage == "proofs" else "bazel-testlogs/runner_test/test.log"
    require(Path(target).stat().st_size > 0, "missing stage output")


if __name__ == "__main__":
    main()
