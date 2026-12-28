"""Reduce a single checked attempt. Never pool retries, incomplete groups or diagnostics."""
from collections import defaultdict
from datetime import datetime
import json
import math
import os
from pathlib import Path
from statistics import median

ROUNDS = set(range(1, 6))
BUILDS = ("launcher", "compile-reaper", "fetch", "clean-debug", "noop", "unit", "suite", "incremental-edit",
          "proofs", "clean-optimized", "optimized-suite")
LOADS = [(n, p) for n in (1, 10, 30) for p in ("adaptive", "fixed")]


def read(path):
    return Path(path).read_text(encoding="utf-8")


def load(path):
    return json.loads(read(path))


def elapsed(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def reduce_group(group):
    if sorted(index for index, _ in group) != sorted(ROUNDS):
        raise ValueError("incomplete or duplicated rounds")
    rows = [row for _, row in sorted(group)]
    if any(row.get("exit_code", 0) != 0 for row in rows):
        raise ValueError("failed phase")
    fields = set.intersection(*(set(r) for r in rows)) - {"round", "exit_code"}
    summary = {}
    for key in sorted(fields):
        values = [row[key] for row in rows]
        if all(type(v) in (int, float) and math.isfinite(v) for v in values):
            summary[key] = dict(median=median(values), low=min(values), high=max(values), raw=values)
    return summary


def job_data(job, run, billing):
    assert job["conclusion"] == "success" and job["labels"] == ["ubuntu-24.04"]
    row = dict(created_to_start_s=elapsed(job["created_at"], job["started_at"]),
               duration_s=elapsed(job["started_at"], job["completed_at"]),
               trigger_to_result_s=elapsed(run["created_at"], job["completed_at"]),
               billed_ms=billing.get(job["id"]))
    for step in job["steps"]:
        if step["conclusion"] == "success" and step["name"].startswith(("Save", "Restore")):
            row[step["name"]] = elapsed(step["started_at"], step["completed_at"])
    assert "Restore pinned compiler" in row
    return row


def runtime(path, groups, sha):
    for sample in path.glob("overlap-*.json"):
        row = load(sample)
        n, r = row["turns"], row["round"]
        assert row["revision"] == sha and row["flavor"] == "checked-study" and row["provider"] == "pi"
        assert n in (1, 10, 30) and sample.name == f"overlap-{n}-{r}.json"
        assert row["starts"] == row["concurrent"] == row["completions"] == n
        assert row["events"] == 5*n and row["exact"]
        for part in ("runner", "providers", "supervisor", "reapers", "hub"):
            assert row[part+"_rss_kib"] >= row[part+"_pss_kib"] > 0
        groups[f"overlap/{n}"].append((r, row))
    for line in read(path / "pacer.jsonl").splitlines():
        row = json.loads(line)
        if "summary" in row:
            continue
        key = "startup" if row["mode"] == "startup" else f"{row['mode']}/{row['turns']}/{row['policy']}"
        groups[key].append((row["round"], row))
    for sample in path.glob("elapsed-*.json"):
        row = load(sample)
        n, r, policy = row["turns"], row["round"], row["policy"]
        assert row["revision"] == sha and row["flavor"] == "checked-study" and row["exit_code"] == 0
        assert sample.name == f"elapsed-{n}-{policy}-{r}.json"
        if n:
            assert (n, policy) in LOADS and row["exact_hub_equality"] and row["checked_at_rest"]
            assert row["rows"] == 2012 * n and row["first_generated_samples"] == n
            assert row["control_generated_samples"] == 10 * n and row["deltas"] == 2000 * n
        else:
            assert row["idle_s"] == 60 and row["beats"] and row["claims"]
        tag = f"http/{n}/{policy}" if n else "idle"
        groups[tag].append((r, row))
        for actor in ("runner", "adapter", "hub"):
            groups[f"{tag}/{actor}"].append((r, row[actor]))


def collect(run, jobs, billing):
    revision = run["head_sha"]
    assert revision == os.environ["GITHUB_SHA"]
    data, groups, errors = {}, defaultdict(list), []
    by_name = {j["name"].split(" / ")[-1]: j for j in jobs}
    for kind, count in (("cold", 5), ("warm", 5), ("runtime", 1)):
        for index in range(1, count + 1):
            name = f"{kind}-{index}"
            path = Path("samples") / f"study-{name}-{run['run_attempt']}"
            try:
                measured = job_data(by_name[name], run, billing)
                if kind == "warm":
                    assert "Restore matching baseline" in measured
                summary = load(path / "summary.json")
                if "app_revision" in run:
                    assert summary["app_revision"] == run["app_revision"] and not summary["failures"]
                    if kind == "warm":
                        assert summary["seed"] in ROUNDS
                assert (summary["revision"], summary["kind"], summary["round"]) == (revision, kind, index)
                assert summary["system"] == "x86_64" and summary["run"] == os.environ["GITHUB_RUN_ID"]
                phases = [json.loads(line) for line in read(path / "phases.jsonl").splitlines()]
                assert phases and all(p["exit_code"] == 0 and p["revision"] == revision and
                                      p["cache"] == kind and p["flavor"] == "checked-study" for p in phases)
                data[name] = dict(job=measured, summary=summary)
                if kind == "runtime":
                    runtime(path, groups, revision)
                    for p in phases:
                        if p["phase"].startswith(("http-", "overlap-")) or p["phase"] == "idle":
                            groups["outer/" + p["phase"]].append((int(p["round"]), p))
                else:
                    groups[kind + "/job"].append((index, measured))
                    for mode in summary["binaries"]:
                        groups[kind + "/bytes/" + mode["mode"]].append((index, mode))
                    for p in phases:
                        if p["phase"] in BUILDS:
                            groups[kind + "/" + p["phase"]].append((index, p))
            except (AssertionError, ValueError, KeyError, OSError) as exc:
                errors.append(f"{name} rejected ({type(exc).__name__})")
    ids = {b["build_id"] for v in data.values() for b in v["summary"]["binaries"]}
    compilers = {v["summary"]["compiler_sha256"] for v in data.values()}
    if len(ids) != 1 or len(compilers) != 1:
        errors.append("Missing or inconsistent compiler or source fingerprint")
    if "app_revision" in run:
        seeds = {v["summary"]["seed"] for k, v in data.items() if k.startswith("warm-")}
        if len(seeds) != 1 or any(f"cold-{i}" not in data for i in seeds):
            errors.append("Missing or inconsistent successful cold cache seed")
    expected = {f"{kind}/{part}" for kind in ("cold", "warm")
                for part in (*BUILDS, "job", "bytes/debug", "bytes/optimized")}
    expected.update(f"{kind}/{n}/{policy}" for n, policy in LOADS for kind in ("sim", "wall", "http"))
    expected.update(f"outer/http-{n}-{policy}" for n, policy in LOADS)
    expected.update(f"{prefix}{n}" for prefix in ("outer/overlap-", "overlap/") for n in (1, 10, 30))
    expected.update(["startup", "idle", "outer/idle"])
    result = {}
    for key in sorted(expected | set(groups)):
        try:
            result[key] = reduce_group(groups[key])
        except ValueError as exc:
            errors.append(f"{key} rejected ({exc})")
    return dict(run=run, workers=data, errors=errors, groups=result)


def render(report):
    run = report["run"]
    title = "INCOMPLETE" if report["errors"] else "Five checked rounds"
    lines = [f"# {title}", "", f"[GitHub Actions]({run['html_url']}) with driver {run['head_sha']}",
             f"and application {run.get('app_revision', run['head_sha'])}", "",
             "Each cell gives the median and range across five successful rounds. CPU includes waited children. "
             "RSS is the largest single process. Ingress latencies are within-round nearest-rank p95 values. "
             "HTTP totals include the adapter and hub. Outer phases include validation. "
             "Overlap uses a barrier snapshot with RSS and PSS summed separately per role.", ""]
    lines.extend("- " + message for message in report["errors"])
    for fields in (("wall_s", "cpu_s", "average_cores", "max_process_rss_kib"),
                   ("created_to_start_s", "duration_s", "trigger_to_result_s", "billed_ms"),
                   ("uploads_per_turn", "first_generated_p95_us", "control_generated_p95_us",
                    "first_committed_p95_us", "control_committed_p95_us", "rows_per_s", "total_cpu_s"),
                   ("elapsed_us", "first_p95_us", "control_p95_us", "elapsed_rows_per_second", "size")):
        lines.extend(["", "| Group | " + " | ".join(fields) + " |", "| --- |" + " ---: |" * len(fields)])
        for name, stats in report["groups"].items():
            if not any(k in stats for k in fields):
                continue
            cells = []
            for key in fields:
                s = stats.get(key)
                cells.append(f"{s['median']:.5g} [{s['low']:.5g}, {s['high']:.5g}]" if s else "—")
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    assert __debug__ and os.environ["GITHUB_ACTIONS"] == "true"
    billed = {j["job_id"]: j["duration_ms"] for osrow in load("timing.json").get("billable", {}).values()
              for j in osrow.get("job_runs", [])}
    run = load("run.json")
    run["app_revision"] = read("ci/study.baseline").strip()
    report = collect(run, load("jobs.json")["jobs"], billed)
    dest = Path("results")
    dest.mkdir(exist_ok=True)
    (dest / "comparison.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    table = render(report)
    (dest / "comparison.md").write_text(table)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        out.write(table)
    if report["errors"]:
        raise SystemExit("Incomplete comparison. See individual jobs and preserved artifacts.")
