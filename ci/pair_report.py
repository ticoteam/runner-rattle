"""Read explicitly pinned study jobs as data. Never execute artifacts or publish logs."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

from report import elapsed, job_data, reduce_group

REPO = "ticoteam/runner-rattle"
RUN = 52389152318
DRIVER = "fa97879e195c0e740b13ae5eeba5af2f5e98a8b8"
APP = "28ceb1fbf56ce0d7c81d02e3a0d8809264ecbe9f"
REFERENCE = "c4cf6bd11319fd042c6d2156ad8bdc991ba35327"
TOOLCHAIN = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
ORIGINAL = {1: 162048979871, 2: 162048979872, 3: 162048979515, 4: 162048980040, 5: 162048979865}
RECOVERY = 52398118923
RECOVERY_REV = "0a1af11a3863ca1ddfa10689c85c7d50c4274ead"
REPLACEMENTS = {2: 162079373831, 5: 162079373225}
SECOND = 52406351876
SECOND_REV = "f5293e422a7935e8d3695a079018da3dfb3f6546"
RETRY = {5: 162107205276}
COMPILER = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
STAGES = ["debug", "unit", "tests", "edit", "proof", "optimized", "validation", "opt-edit"]
BUILDS = ("debug", "debug-noop", "debug-edit", "unit", "proofs",
          "optimized", "optimized-noop", "optimized-edit")
MEASURED = (*BUILDS, "compile-reaper", "fetch", "debug-suite", "optimized-suite")
LEGS = ("cold", "warm")
MODES = ("debug", "optimized")
NUMBERS = range(1, 6)


def api(suffix):
    return subprocess.check_output(["gh", "api", "--allow-escape-sequences",
                                    f"repos/{REPO}/actions/{suffix}"])


def read_counts(lines):
    """Pair each Bazel summary with the exit record of the same command."""
    pending, counts = None, {}
    for line in lines:
        if "INFO:" in line:
            match = re.search(r"INFO: \d+ process(?:es)?(?:: (.*))?\.\s*$", line)
            if match:
                pending = {}
                for number, label in re.findall(r"(\d+) ([^,]+)", match[1] or ""):
                    if label not in {"disk cache hit", "action cache hit", "internal",
                                     "processwrapper-sandbox", "linux-sandbox", "local", "worker"}:
                        label = "other"
                    pending[label] = pending.get(label, 0) + int(number)
        if "RESOURCE {" not in line:
            continue
        row = json.loads(line.split("RESOURCE ", 1)[1])
        leg, stage = row["cache"], row["phase"]
        if stage in BUILDS and row.get("flavor") == f"paired-{leg}":
            assert pending is not None and leg in LEGS and (leg, stage) not in counts
            counts[leg, stage] = pending
        pending = None
    assert set(counts) == {(leg, stage) for leg in LEGS for stage in BUILDS}
    return counts


def counts_controls():
    lines = []
    for leg in LEGS:
        for stage in BUILDS:
            lines.append("INFO: 59 processes: 54 disk cache hit, 5 internal.")
            lines.append("RESOURCE " + json.dumps(dict(cache=leg, phase=stage, flavor="paired-" + leg)))
    assert read_counts(lines)["warm", "debug"] == {"disk cache hit": 54, "internal": 5}
    for bad in (lines[:-2], lines[1:], lines + lines[:2]):
        try:
            read_counts(bad)
        except AssertionError:
            continue
        raise ValueError("Invalid action evidence accepted")


def nonnegative(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def pressure(records):
    """Sampled host counters only. Exclude the unsampled tail of each stage."""
    *rows, end = records
    assert type(end["exit_code"]) is int and end["exit_code"] == 0
    valid = [r for r in rows if "unavailable" not in r]
    result = dict(samples=len(valid), unavailable=len(rows) - len(valid),
                  stage_s=end["elapsed_s"], counter_span_s=None, memory_full_us=None,
                  oom_kills=None, max_swap_kib=None, min_available_kib=None,
                  max_compilers=None, max_compiler_rss_kib=None)
    if not valid:
        return result
    times = [r["elapsed_s"] for r in valid] + [end["elapsed_s"]]
    assert all(map(nonnegative, times)) and times == sorted(times)
    compilers = [r["live"].get("compiler", {}) for r in valid]
    result["max_compilers"] = max(c.get("count", 0) for c in compilers)
    result["max_compiler_rss_kib"] = max((c["max_rss_kib"] for c in compilers if c), default=None)
    ram = [r["host_kib"] for r in valid]
    result["max_swap_kib"] = max(r["SwapTotal"] - r["SwapFree"] for r in ram)
    result["min_available_kib"] = min(r["MemAvailable"] for r in ram)
    if len(valid) > 1:
        result["counter_span_s"] = round(times[-2] - times[0], 2)
        for section, field, out in [("host_memory_pressure_us", "full", "memory_full_us"),
                                    ("host_pages", "oom_kill", "oom_kills")]:
            first, last = (r.get(section, {}).get(field) for r in (valid[0], valid[-1]))
            if first is not None and last is not None and last >= first:
                result[out] = last - first
    return result


def pressure_controls():
    start = dict(elapsed_s=0, live={}, host_memory_pressure_us={"full": 100},
                 host_kib=dict(SwapTotal=10, SwapFree=9, MemAvailable=30), host_pages=dict(oom_kill=1))
    last = dict(start, elapsed_s=15, live={"compiler": dict(count=1, max_rss_kib=15)},
                host_memory_pressure_us={"full": 350}, host_pages=dict(oom_kill=1),
                host_kib=dict(SwapTotal=10, SwapFree=6, MemAvailable=20))
    end = dict(exit_code=0, elapsed_s=19)
    assert pressure([start, end])["memory_full_us"] is None
    assert pressure([dict(unavailable="OSError"), end])["max_compilers"] is None
    p = pressure([start, last, end])
    assert (p["counter_span_s"], p["memory_full_us"], p["oom_kills"]) == (15, 250, 0)
    assert (p["max_swap_kib"], p["min_available_kib"], p["max_compilers"]) == (4, 20, 1)


def check_binary(folder, item, mode, number, leg, source_id):
    assert item["original"] == item["noop"]
    assert item["original"]["stamp"] == source_id
    for label in ("original", "noop", "edited"):
        row = item[label]
        marker = "dev" if label != "edited" else f"dev-probe-{number}-{leg}-{mode}"
        assert row["release"] == marker and row["size"] > 0
        for key, length in [("sha256", 64), ("stamp", 16)]:
            assert len(row[key]) == length and re.fullmatch("[a-f0-9]+", row[key])
            if label == "edited":
                assert row[key] != item["original"][key]
        for flag, expected in (("release", marker), ("build-id", row["stamp"])):
            assert (folder / f"{mode}-{label}-{flag}.txt").read_text().strip() == expected


def read_leg(folder, number, leg, run):
    data = json.loads((folder / "pair.json").read_text())
    info = data["identity"]
    assert info["revision"] == run["head_sha"] and info["app_revision"] == APP
    assert info["run"] == str(run["id"]) and info["attempt"] == "1"
    assert info["reference"] == REFERENCE and info["toolchain"] == TOOLCHAIN
    assert info["round"] == number and info["cache"] == leg
    assert info["compiler"] == COMPILER and info["bazel"] == "9.3.1"
    assert info["flags"] == ["--jobs=3", "--sandbox_default_allow_network=false"]
    assert data["stages"] == STAGES + (["transfer"] if leg == "cold" else [])
    assert all(nonnegative(value) for value in data["elapsed_s"].values())
    for mode in MODES:
        check_binary(folder, data["builds"][mode], mode, number, leg, data["source_id"])
    if leg == "cold":
        for mode in (*MODES, "proofs"):
            amount = data["transfer"][mode]
            expected = (data["proof_seed_entries"] if mode == "proofs"
                        else data["builds"][mode]["seed_entries"])
            assert amount["entries"] == expected and expected > 0 and amount["bytes"] > 0
        assert data["elapsed_s"]["verified-cache-move"] > 0
    phases, ram = {}, set()
    for line in (folder / "phases.jsonl").read_text().splitlines():
        row = json.loads(line)
        assert row["revision"] == run["head_sha"] and row["app_revision"] == APP
        assert row["run"] == str(run["id"]) and row["attempt"] == "1"
        assert row["cache"] == leg and row["round"] == str(number)
        assert row["architecture"] == "x86_64" and row["cores"] == 4
        assert type(row["exit_code"]) is int and row["exit_code"] == 0
        ram.add(row["ram_kib"])
        name = row["phase"]
        if name in MEASURED:
            assert name not in phases
            values = {k: row[k] for k in ("wall_s", "cpu_s", "max_process_rss_kib", "exit_code")}
            assert all(nonnegative(v) for v in values.values())
            phases[name] = values
    assert set(phases) == set(MEASURED) and len(ram) == 1
    data.update(ram_kib=ram.pop(), phases=phases)
    data["pressure"] = {}
    for stage in data["stages"]:
        path = folder / f"pair-{stage}-pressure.jsonl"
        try:
            data["pressure"][stage] = pressure([json.loads(s) for s in path.read_text().splitlines()])
        except (AssertionError, KeyError, OSError, TypeError, ValueError) as error:
            # An unavailable host observation must not discard a measured command.
            data["pressure"][stage] = {"issue": type(error).__name__}
    return data


def collect_job(job, number, timing, run):
    assert job["run_attempt"] == 1 and job["run_id"] == run["id"]
    counts = read_counts(api(f"jobs/{job['id']}/logs").decode(errors="replace").splitlines())
    result = dict(job=job["id"], run=run["id"], driver=run["head_sha"], timing=timing)
    for leg in LEGS:
        suffix = "transfer" if leg == "cold" else "opt-edit"
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run(["gh", "run", "download", str(run["id"]), "-R", REPO, "-D", temp,
                            "-n", f"pair-{number}-1-{leg}-{suffix}"], check=True)
            data = result[leg] = read_leg(Path(temp), number, leg, run)
        data["actions"] = {stage: counts[leg, stage] for stage in BUILDS}
    for mode in MODES:
        assert result["cold"]["builds"][mode]["original"] == result["warm"]["builds"][mode]["original"]
    assert result["cold"]["ram_kib"] == result["warm"]["ram_kib"]
    result["observed_restore"] = all(counts["warm", mode].get("disk cache hit", 0) > 0
                                     for mode in (*MODES, "proofs"))
    return result


def summarize(samples):
    assert sorted(samples) == list(NUMBERS)
    originals, edits = set(), []
    for pair in samples.values():
        assert pair["observed_restore"]
        for leg in LEGS:
            original = pair[leg]
            originals.add(tuple(original["builds"][m]["original"]["sha256"] for m in MODES))
            edits.extend(original["builds"][m]["edited"] for m in MODES)
    assert len(originals) == 1 and len(edits) == 20
    for field in ("sha256", "stamp", "release"):
        assert len({edit[field] for edit in edits}) == len(edits)
    summary = {"jobs": reduce_group([(n, value["timing"]) for n, value in samples.items()])}
    for leg in LEGS:
        summary[leg] = {phase: reduce_group([(n, value[leg]["phases"][phase])
                                             for n, value in samples.items()]) for phase in MEASURED}
    summary["transfer"] = reduce_group([(n, {"wall_s": v["cold"]["elapsed_s"]["verified-cache-move"]})
                                        for n, v in samples.items()])
    return summary


def workflow(run_id, revision, path, expected):
    run = json.loads(api(f"runs/{run_id}/attempts/1"))
    assert run["id"] == run_id and run["run_attempt"] == 1
    assert run["head_sha"] == revision and run["head_branch"] == "mchusma/runner-rattle"
    assert run["path"] == ".github/workflows/" + path and run["event"] == "push"
    assert run["head_repository"]["full_name"] == REPO
    assert run["actor"]["login"] == run["triggering_actor"]["login"] == "mchusma"
    assert run["status"] == "completed"
    jobs = json.loads(api(f"runs/{run_id}/attempts/1/jobs"))["jobs"]
    assert len(jobs) == len(expected)
    by_id = {job["id"]: job for job in jobs}
    for n, job_id in expected.items():
        job = by_id[job_id]
        assert job["name"] == f"Checked pair {n}" and job["run_id"] == run_id
        assert job["run_attempt"] == 1 and job["head_sha"] == revision
    try:
        billing = json.loads(api(f"runs/{run_id}/timing")).get("billable", {})
    except subprocess.CalledProcessError:
        billing = {}
    charged = {j["job_id"]: j["duration_ms"] for b in billing.values() for j in b.get("job_runs", [])}
    return run, by_id, charged


def selection(number, recover, second):
    """Ordered provenance of a single pair. Never switch workers between legs."""
    assert not second or recover
    chain = [(RUN, ORIGINAL[number])]
    if recover and number in REPLACEMENTS:
        chain.append((RECOVERY, REPLACEMENTS[number]))
    if second and number in RETRY:
        chain.append((SECOND, RETRY[number]))
    return chain


def loss(number, study, job_id, replacement):
    run, jobs, charges = study
    job = jobs[job_id]
    assert job["id"] == job_id and job["conclusion"] == "failure"
    return dict(pair=number, run=run["id"], job=job_id, result="lost communication",
                created_to_start_s=elapsed(job["created_at"], job["started_at"]),
                duration_s=elapsed(job["started_at"], job["completed_at"]),
                trigger_to_result_s=elapsed(run["created_at"], job["completed_at"]),
                billed_ms=charges.get(job_id), replacement=replacement)


def selection_controls():
    try:
        selection(5, False, True)
    except AssertionError:
        pass
    else:
        raise ValueError("Skipped the first recovery")
    for n in NUMBERS:
        first = [(RUN, ORIGINAL[n])]
        assert selection(n, False, False) == first
        both = first + ([(RECOVERY, REPLACEMENTS[n])] if n in (2, 5) else [])
        assert selection(n, True, False) == both
        assert selection(n, True, True) == both + ([(SECOND, RETRY[5])] if n == 5 else [])
    for cases, next_jobs in ((ORIGINAL, REPLACEMENTS), (REPLACEMENTS, RETRY)):
        for n, replacement in next_jobs.items():
            job_id = cases[n]
            study = ({}, {job_id: dict(id=job_id, conclusion="success")}, {})
            try:
                loss(n, study, job_id, replacement)
            except AssertionError:
                continue
            raise ValueError("Replaced a successful sample")


def main():
    if not __debug__ or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Requires a trusted measurement job with assertions enabled")
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--recovery", type=int, choices=[RECOVERY])
    parser.add_argument("--second-recovery", type=int, choices=[SECOND])
    options = parser.parse_args()
    if options.second_recovery and not options.recovery:
        parser.error("--second-recovery requires --recovery")
    counts_controls()
    pressure_controls()
    selection_controls()
    studies = {RUN: workflow(RUN, DRIVER, "paired.yml", ORIGINAL)}
    if options.recovery:
        studies[RECOVERY] = workflow(RECOVERY, RECOVERY_REV, "paired-recovery.yml", REPLACEMENTS)
    if options.second_recovery:
        studies[SECOND] = workflow(SECOND, SECOND_REV, "paired-recovery.yml", RETRY)
    rows, gaps, losses, recovery_losses = {}, [], [], []
    for n in NUMBERS:
        chain = selection(n, options.recovery, options.second_recovery)
        if n in REPLACEMENTS:
            losses.append(loss(n, studies[RUN], ORIGINAL[n], chain[1][1] if len(chain) > 1 else None))
        if n in RETRY and RECOVERY in studies:
            recovery_losses.append(loss(n, studies[RECOVERY], REPLACEMENTS[n],
                                        chain[2][1] if len(chain) > 2 else None))
        run_id, job_id = chain[-1]
        run, selected, charged = studies[run_id]
        job = selected[job_id]
        try:
            rows[n] = collect_job(job, n, job_data(job, run, charged), run)
        except (AssertionError, ValueError, TypeError, OSError, KeyError, subprocess.CalledProcessError) as error:
            gaps.append(dict(pair=n, run=run_id, job=job_id, result=job["conclusion"], issue=type(error).__name__))
    result = dict(run=RUN, revision=DRIVER, app_revision=APP, recovery=options.recovery,
                  second_recovery=options.second_recovery, original_losses=losses,
                  recovery_losses=recovery_losses, samples=rows, rejected=gaps)
    try:
        result["summary"] = summarize(rows)
    finally:
        Path("paired-results.json").write_text(json.dumps(result, indent=2) + "\n")
    print("Five matched pairs with observed cache reuse, both no-ops and 20 distinct edits")


if __name__ == "__main__":
    main()
