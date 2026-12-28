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
assert set(("compile", "unit", "suite", "models", "children")) <= {r["phase"] for r in rows}
for r in rows:
    assert r["wall_s"] > 0 and r["max_process_rss_kib"] > 0
    assert r["cpu_s"] == r["user_s"] + r["system_s"]
    assert r["average_cores"] == r["cpu_s"] / r["wall_s"]
    assert all(r[k] >= 0 for k in ("fs_input_blocks", "fs_output_blocks", "voluntary_switches",
                                  "involuntary_switches"))
print("Validated Linux process and waited-child accounting, including an expected exit 7")
