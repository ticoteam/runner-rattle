"""Observe one hosted measurement. Never log process names, arguments or paths."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

assert __debug__ and os.getenv("GITHUB_ACTIONS") == "true"
stage = sys.argv[1] if len(sys.argv) > 1 else "unit"
paired = stage.startswith("pair-")
assert paired or stage in {"unit", "debug", "tests", "edit", "proof", "optimized", "validation", "combined"}
command = [sys.executable, "ci/study.py", stage] if len(sys.argv) > 1 else ["bash", "ci/checked.sh", "unit"]
if paired:
    part = stage.removeprefix("pair-")
    assert part in {"debug", "unit", "tests", "edit", "proof", "optimized", "validation", "opt-edit", "transfer"}
    command = [sys.executable, str(Path(__file__).with_name("pair.py")), part]
if stage == "combined":
    command = [sys.executable, "ci/resources.py", "combined", "bazel", "--batch", "test",
               "--jobs=1", "--sandbox_default_allow_network=false",
               "--disk_cache=" + os.environ["RUNNER_TEMP"] + "/stdlib-actions",
               "--nobuild_tests_only", "--nocache_test_results", "--test_output=errors",
               "//:runner.tests", "//:runner_test"]
dest = Path(f"measurements/{stage}-pressure.jsonl")
dest.parent.mkdir(exist_ok=True)
start = time.monotonic()


def fields(path, keys):
    found = {}
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        name = parts[0].rstrip(":")
        if name in keys:
            found[name] = int(parts[1])
    return found


def snapshot(root):
    sample = dict(elapsed_s=round(time.monotonic() - start, 2), timestamp_ns=time.time_ns(),
                  host_cpu=fields("/proc/stat", {"ctxt", "procs_running", "procs_blocked"}),
                  disk_free_kib=os.statvfs(".").f_bavail * os.statvfs(".").f_frsize // 1024,
                  host_kib=fields("/proc/meminfo", {"MemAvailable", "SwapTotal", "SwapFree"}),
                  host_pages=fields("/proc/vmstat", {"pswpin", "pswpout", "pgmajfault", "oom_kill"}))
    for resource in ("cpu", "memory", "io"):
        pressure = Path("/proc/pressure") / resource
        if pressure.is_file():
            sample[f"host_{resource}_pressure_us"] = {line.split()[0]: int(line.split("total=")[1])
                                                     for line in pressure.read_text().splitlines()}
    table = {}
    for proc in Path("/proc").glob("[0-9]*/stat"):
        try:
            stat = proc.read_text(errors="replace")
            name, data = stat.rsplit(")", 1)
            data = data.split()
            table[int(proc.parent.name)] = (int(data[1]), name.split("(", 1)[1], data)
        except (OSError, IndexError, ValueError):
            continue
    selected = {root}
    while True:
        more = {pid for pid, (ppid, _, _) in table.items() if ppid in selected} - selected
        if not more:
            break
        selected.update(more)
    groups = {}
    for pid in selected & table.keys():
        _, name, data = table[pid]
        role = ("compiler" if name.startswith("rattle") else "unit" if name.startswith("runner")
                else "build" if name.startswith(("bazel", "java")) else "other")
        group = groups.setdefault(role, dict(count=0, cpu_ticks=0, max_rss_kib=0, threads=0, blocked=0))
        group["count"] += 1
        group["cpu_ticks"] += int(data[11]) + int(data[12])
        group["threads"] += int(data[17])
        group["blocked"] += int(data[0] == "D")
        group["max_rss_kib"] = max(group["max_rss_kib"], int(data[21]) * os.sysconf("SC_PAGE_SIZE") // 1024)
    sample.update(live=groups, ticks_per_second=os.sysconf("SC_CLK_TCK"))
    return sample


def record(row):
    line = json.dumps(row, sort_keys=True)
    with dest.open("a") as stream:
        print(line, file=stream)
    print(stage.upper() + "_SAMPLE", line, flush=True)


with subprocess.Popen(command) as unit:
    while True:
        try:
            record(snapshot(unit.pid))
        except (OSError, IndexError, ValueError) as error:
            record(dict(unavailable=type(error).__name__))
        try:
            status = unit.wait(timeout=15 if len(sys.argv) > 1 else 60)
            break
        except subprocess.TimeoutExpired:
            pass
record(dict(exit_code=status, elapsed_s=round(time.monotonic() - start, 2), timestamp_ns=time.time_ns()))
raise SystemExit(status if status >= 0 else 128 - status)
