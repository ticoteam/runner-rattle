"""Hosted instrumentation control. Verify failures survive as measurements."""
from pathlib import Path
import json
import os
import sys
from resources import run

assert __debug__ and os.getenv("GITHUB_ACTIONS") == "true"
assert run("expected-exit-7", [sys.executable, "-c", "raise SystemExit(7)"]) == 7
rows = [json.loads(s) for s in Path("measurements/phases.jsonl").read_text().splitlines()]
assert rows[-1]["phase"] == "expected-exit-7" and rows[-1]["exit_code"] == 7
lane = os.environ["DIALECT_LANE"]
expected = {"compile-reaper"}
if lane == "wire":
    expected.update(["compile-wire", "wire", "disk-traffic", "overlap-1", "overlap-10", "overlap-30"])
else:
    expected.update(["compile", "suite"])
    if lane == "core":
        expected.update(["unit", "compile-unit"])
    if lane == "admission":
        expected.update("preparation-" + case for case in ("fast", "slow", "refusal", "stop", "expired"))
    for line in Path("ci/test.sh").read_text().splitlines():
        if line.startswith(f"phase {lane} "):
            expected.add(line.split()[2])
    assert len(expected) > 5
missing = expected - {r["phase"] for r in rows}
assert not missing, (lane, sorted(missing))
for r in rows:
    assert r["wall_s"] > 0 and r["max_process_rss_kib"] > 0
    assert r["cpu_s"] == r["user_s"] + r["system_s"]
    assert r["average_cores"] == r["cpu_s"] / r["wall_s"]
    assert all(r[k] >= 0 for k in ("fs_input_blocks", "fs_output_blocks", "voluntary_switches",
                                  "involuntary_switches"))
print("Validated Linux process and waited-child accounting, including an expected exit 7")
