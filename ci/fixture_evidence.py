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

# These are call outcomes within a single process, never additional command
# exits or CPU charges. A missing call does not inherit its parent's result.
nested = root / "worktree-cases.jsonl"
if nested.exists():
    for line in nested.read_text().splitlines():
        row = json.loads(line)
        assert row["run"] == run and row["revision"] == sha and type(row["passed"]) is bool
        mode = row["flavor"]
        if mode not in ("checked", "optimized"):
            continue
        case = row["fixture"]
        assert Path(case).parent == Path("tests/worktrees") and Path(case).is_file()
        assert row["method"] in ("exercise", "refresh")
        observed[mode, case].append(["worktrees/" + row["method"], 0 if row["passed"] else 1])


# A partial run can establish failure, but a successful prefix alone cannot
# establish success. Keep individual call records separate from command costs.
expected_calls = {
    "tests/afterwatch/claude_stop.py": {"main"},
    "tests/isolation/sweep.py": {"sweep_decisions", "sweep_groups"},
    "tests/state/artifacts.py": {"exercise"},
    "tests/state/drive.py": {"exercise"},
    "tests/state/steps.py": {"exercise/" + key for key in ("live", "goal", "inputs")},
    "tests/state/stops.py": {"exercise/" + key for key in (
        "late", "queue", "loss", "prior", "zero", "timeout", "busy", "goals", "drain")},
}
for name in ("mirrors", "configuration", "partial", "gitrun", "assignment", "edits",
             "files", "burst", "backlog", "instructions", "healing", "formats"):
    expected_calls[f"tests/repositories/{name}.py"] = {"exercise"}

calls = defaultdict(dict)
direct = root / "fixture-calls.jsonl"
if direct.exists():
    for line in direct.read_text().splitlines():
        row = json.loads(line)
        assert row["run"] == run and row["revision"] == sha and type(row["passed"]) is bool
        mode, case, method = row["flavor"], row["fixture"], row["method"]
        if mode not in ("checked", "optimized"):
            continue
        assert case in expected_calls and Path(case).is_file()
        assert method in expected_calls[case] and method not in calls[mode, case], (mode, case, method)
        calls[mode, case][method] = 0 if row["passed"] else 1

for (mode, case), methods in calls.items():
    if set(methods) == expected_calls[case] or any(methods.values()):
        group = Path(case).parent.name
        observed[mode, case].extend([group + "/" + name, code] for name, code in sorted(methods.items()))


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
        for case, required in expected_calls.items():
            actual = calls[mode, case]
            assert set(actual) == required and not any(actual.values()), (mode, case, actual)
        for name in ("maintenance", "refused_history", "initialization", "personal", "capacity",
                     "call_memory", "push_credits", "moved", "merge_retained"):
            assert observed[mode, "tests/worktrees/" + name + ".py"], name
        assert {entry[0] for entry in observed[mode, "tests/worktrees/chat.py"]} == {
            "worktrees/exercise", "worktrees/refresh"}
        assert counts[mode]["fixture failed"] == 0
