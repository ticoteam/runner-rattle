"""Linux wait4 accounting, one record per phase. stdout and stderr are inherited."""
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time


def metrics(usage, seconds):
    cpu = usage.ru_utime + usage.ru_stime
    return dict(wall_s=seconds, user_s=usage.ru_utime, system_s=usage.ru_stime,
                cpu_s=cpu, average_cores=cpu / seconds if seconds > 0 else None,
                max_process_rss_kib=usage.ru_maxrss,
                fs_input_blocks=usage.ru_inblock, fs_output_blocks=usage.ru_oublock,
                voluntary_switches=usage.ru_nvcsw, involuntary_switches=usage.ru_nivcsw,
                major_faults=usage.ru_majflt, minor_faults=usage.ru_minflt)


def run(label, command, *, stdout=None):
    start = time.perf_counter_ns()
    proc = subprocess.Popen(command, stdout=stdout)
    _, status, usage = os.wait4(proc.pid, 0)
    elapsed = (time.perf_counter_ns() - start) / 1e9
    proc.returncode = os.waitstatus_to_exitcode(status)
    row = metrics(usage, elapsed)
    # Only the public test entry point. Never serialize arguments or cwd.
    if len(command) >= 2 and isinstance(command[1], str):
        entry = Path(command[1])
        if entry.parts[:1] == ("tests",) and ".." not in entry.parts and entry.suffix in (".py", ".sh"):
            row["fixture"] = entry.as_posix()
    row.update(phase=label, exit_code=proc.returncode, revision=os.environ["GITHUB_SHA"],
               app_revision=os.getenv("APP_REVISION", os.environ["GITHUB_SHA"]),
               run=os.environ["GITHUB_RUN_ID"], attempt=os.environ["GITHUB_RUN_ATTEMPT"],
               architecture=platform.machine(), cores=os.cpu_count(),
               ram_kib=os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 1024,
               flavor=os.getenv("MEASURE_FLAVOR", "auxiliary"), cache=os.getenv("CACHE_STATE"),
               round=os.getenv("STUDY_ROUND"))
    dest = Path("measurements")
    dest.mkdir(exist_ok=True)
    raw = json.dumps(row, sort_keys=True)
    with (dest / "phases.jsonl").open("a", encoding="utf8") as output:
        output.write(raw + "\n")
    print("RESOURCE", raw, file=sys.stderr, flush=True)
    return proc.returncode if proc.returncode >= 0 else 128 - proc.returncode


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "linux":
        raise SystemExit("hosted Linux action expected")
    raise SystemExit(run(sys.argv[1], sys.argv[2:]))
