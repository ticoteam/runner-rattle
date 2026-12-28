"""Measure one runner child, including CLI startup and any embedded test hub."""
import json
import os
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ci"))
from resources import metrics

binary, mode = sys.argv[1:3]
args = [binary, "--delivery"]
with tempfile.TemporaryDirectory() as directory:
    if mode == "startup":
        args.append(mode)
    else:
        turns, policy = sys.argv[3:]
        args.extend(["bench", turns, policy])
        if mode == "wall":
            args.append(directory)
    start = time.perf_counter_ns()
    child = subprocess.run(args, stdout=subprocess.PIPE)
    output = child.stdout
    elapsed_us = (time.perf_counter_ns() - start) / 1000
    cost = resource.getrusage(resource.RUSAGE_CHILDREN)
    if child.returncode:
        print(json.dumps(dict(mode=mode, round=int(os.environ.get("DELIVERY_ROUND", "1")),
                              turns=int(sys.argv[3]) if mode != "startup" else None,
                              policy=sys.argv[4] if mode != "startup" else None,
                              exit_code=child.returncode, **metrics(cost, elapsed_us / 1e6))), flush=True)
        child.check_returncode()

if mode == "startup":
    assert output.strip() == b"delivery"
    row = {"mode": mode, "binary_bytes": os.stat(binary).st_size}
else:
    row = json.loads(output)
    size = int(turns)
    assert row["turns"] == size and row["mode"] == mode and row["policy"] == policy
    assert row["rows"] == size * 2012 and row["deltas"] == size * 2000
    assert row["clock_us"] >= 20_090_000 + 7000 * (size - 1)
    if mode == "sim" and size == 1 and policy == "adaptive":
        # The lone first delta reaches ingress at emission. Writer service
        # still contributes to the request time until the acknowledgement.
        assert row["first_p95_us"] == row["first_commit_p95_us"] == 0
        assert row["upload_p95_us"] >= 3015
    row["uploads_per_turn"] = row["uploads"] / size
    row["elapsed_rows_per_second"] = row["rows"] * 1e6 / elapsed_us
    row["clock_rows_per_second"] = row["rows"] * 1e6 / row["clock_us"]
row.update(
    round=int(os.environ.get("DELIVERY_ROUND", "1")),
    elapsed_us=elapsed_us,
    user_cpu_s=cost.ru_utime,
    system_cpu_s=cost.ru_stime,
    peak_rss_kib=cost.ru_maxrss,
)
row.update(metrics(cost, elapsed_us / 1e6), exit_code=0)
print(json.dumps(row, sort_keys=True))
