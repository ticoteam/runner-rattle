"""Read a single fixed study as data. Never execute artifacts or publish logs."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

from report import job_data, reduce_group

REPO = "ticoteam/runner-rattle"
RUN = 52389152318
DRIVER = "fa97879e195c0e740b13ae5eeba5af2f5e98a8b8"
APP = "28ceb1fbf56ce0d7c81d02e3a0d8809264ecbe9f"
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


def read_leg(folder, number, leg):
    data = json.loads((folder / "pair.json").read_text())
    info = data["identity"]
    assert info["revision"] == DRIVER and info["app_revision"] == APP
    assert info["run"] == str(RUN) and info["attempt"] == "1"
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
        assert row["revision"] == DRIVER and row["app_revision"] == APP
        assert row["run"] == str(RUN) and row["attempt"] == "1"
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


def collect_job(job, number, timing):
    assert job["run_attempt"] == 1 and job["name"] == f"Checked pair {number}"
    counts = read_counts(api(f"jobs/{job['id']}/logs").decode(errors="replace").splitlines())
    result = dict(job=job["id"], timing=timing)
    for leg in LEGS:
        suffix = "transfer" if leg == "cold" else "opt-edit"
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run(["gh", "run", "download", str(RUN), "-R", REPO, "-D", temp,
                            "-n", f"pair-{number}-1-{leg}-{suffix}"], check=True)
            data = result[leg] = read_leg(Path(temp), number, leg)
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


def main():
    if not __debug__ or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Requires a trusted measurement job with assertions enabled")
    counts_controls()
    pressure_controls()
    run = json.loads(api(f"runs/{RUN}/attempts/1"))
    assert run["head_sha"] == DRIVER and run["head_branch"] == "mchusma/runner-rattle"
    assert run["path"] == ".github/workflows/paired.yml" and run["event"] == "push"
    assert run["head_repository"]["full_name"] == REPO and run["actor"]["login"] == "mchusma"
    assert run["status"] == "completed"
    jobs = json.loads(api(f"runs/{RUN}/attempts/1/jobs"))["jobs"]
    assert len(jobs) == 5
    try:
        billing = json.loads(api(f"runs/{RUN}/timing")).get("billable", {})
    except subprocess.CalledProcessError:
        billing = {}
    charged = {j["job_id"]: j["duration_ms"] for b in billing.values() for j in b.get("job_runs", [])}
    rows, gaps = {}, []
    for n in NUMBERS:
        job, = [j for j in jobs if j["name"] == f"Checked pair {n}"]
        try:
            rows[n] = collect_job(job, n, job_data(job, run, charged))
        except (AssertionError, ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
            gaps.append(dict(pair=n, job=job["id"], result=job["conclusion"], issue=type(error).__name__))
    result = dict(run=RUN, revision=DRIVER, app_revision=APP, samples=rows, rejected=gaps)
    try:
        result["summary"] = summarize(rows)
    finally:
        Path("paired-results.json").write_text(json.dumps(result, indent=2) + "\n")
    print("Five matched pairs with observed cache reuse, both no-ops and 20 distinct edits")


if __name__ == "__main__":
    main()
