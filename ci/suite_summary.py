"""Publish only phase names and resource accounting, never fixture contents."""
import json
import os
from pathlib import Path
import re
import sys

assert __debug__ and os.environ["GITHUB_ACTIONS"] == "true"
mode = sys.argv[1]
assert mode in ("checked", "optimized")
folder = Path("measurements")
records = [json.loads(line) for line in (folder / "phases.jsonl").read_text().splitlines()]
rows = [r for r in records if r["flavor"] == mode]
for row in rows:
    assert row["revision"] == os.environ["GITHUB_SHA"]
    assert row["run"] == os.environ["GITHUB_RUN_ID"]
    assert re.fullmatch("[a-zA-Z0-9_.-]+", row["phase"])
suites = [r for r in rows if r["phase"] == "suite"]
assert len(suites) <= 1
failed = [r for r in rows if r["exit_code"] != 0]
verdict = "incomplete" if not suites else "failed" if suites[0]["exit_code"] else "passed"
lines = [f"## {mode.capitalize()} application checkpoint ({verdict})", "",
         f"{len(rows)} phase records including builds and nested tests. Times overlap.",
         "Maximum RSS is for one process. Raw measurements include waited children.", "",
         "| Phase | Exit | Wall seconds | CPU seconds | Peak KiB |",
         "| --- | ---: | ---: | ---: | ---: |"]
for r in sorted(rows, key=lambda r: r["exit_code"] == 0):
    lines.append(f'| {r["phase"]} | {r["exit_code"]} | {r["wall_s"]:.3f} | '
                 f'{r["cpu_s"]:.3f} | {r["max_process_rss_kib"]} |')
report = "\n".join(lines) + "\n"
(folder / (mode + "-checkpoint.md")).write_text(report)
with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as out:
    out.write(report)
print(mode, verdict, "nonzero phases", [r["phase"] for r in failed])
if not suites or (not suites[0]["exit_code"] and any("fixture" in r for r in failed)):
    raise SystemExit("Missing suite receipt or inconsistent success")
