"""Index fixture execution by reference location without inferring equivalence."""
from collections import Counter, defaultdict
import json
import os
from pathlib import Path

root = Path("measurements")
run, sha = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_SHA"]
assert __debug__ and os.environ["GITHUB_ACTIONS"] == "true"
tests = [json.loads(line) for line in Path("inventory/tests.jsonl").read_text().splitlines()]
assert tests and len({(row["reference"], row["line"]) for row in tests}) == len(tests)
phases = [json.loads(line) for line in (root / "phases.jsonl").read_text().splitlines()]
observed = defaultdict(list)
builds = {}
for row in phases:
    assert row["run"] == run and row["revision"] == sha
    mode = row["flavor"]
    if mode not in ("checked", "optimized"):
        continue
    if row["phase"] in ("debug", "optimized", "unit", "proofs", "suite"):
        builds[f'{mode}/{row["phase"]}'] = row["exit_code"]
    if "fixture" in row:
        observed[mode, row["fixture"]].append([row["phase"], row["exit_code"]])


def observation(mode, case):
    if case["checked_result"] == "skipped":
        return {"status": "omitted"}
    if case["status"] != "partial-fixture":
        return {"status": "gap"}
    records = observed[mode, case["test_candidate"]]
    if not records:
        return {"status": "no direct record"}
    assert builds.get(mode + ("/debug" if mode == "checked" else "/optimized")) == 0
    return dict(status="fixture failed" if any(code for _, code in records) else "fixture passed",
                phases=records)


modes = ("checked", "optimized")
counts = {mode: Counter() for mode in modes}
with (root / "fixture-evidence.jsonl").open("w") as output:
    for case in tests:
        data = {mode: observation(mode, case) for mode in modes}
        for mode in modes:
            counts[mode][data[mode]["status"]] += 1
        print(json.dumps(dict(case, revision=sha, run=run, execution=data), sort_keys=True), file=output)
summary = dict(revision=sha, run=run, phase_exit_codes=builds, reference_rows=len(tests), counts=counts)
(root / "fixture-summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as report:
    print("## Reference rows by mapped fixture outcome", file=report)
    print("These counts describe partial fixtures. They do not establish reference parity.", file=report)
    print("\n| Application | Fixture passed | Fixture failed | No direct record | Gaps | Omitted |", file=report)
    print("|---|---:|---:|---:|---:|---:|", file=report)
    for mode, stats in counts.items():
        keys = ("fixture passed", "fixture failed", "no direct record", "gap", "omitted")
        print("|", mode, "|", " | ".join(str(stats[k]) for k in keys), "|", file=report)
print(json.dumps(summary, sort_keys=True))
for mode in modes:
    if builds.get(mode + "/suite") == 0:
        assert observed[mode, "tests/providers/replay.py"] and observed[mode, "tests/lifecycle/formal.py"]
        assert counts[mode]["fixture failed"] == 0
