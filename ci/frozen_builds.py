"""Read only the named GitHub artifacts as data. Keep every failed job visible."""
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

from report import BUILDS, job_data, load, read, reduce_group

REPO = "ticoteam/runner-rattle"
APP = "5b4aea18445531a5493dec32e2b2fc0fa044c623"
COMPILER = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
TOOLCHAIN = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
# These are the two original executable digests recorded by the cold-5 seed.
DEBUG = "88b3c19cdfc2cc86d021c8719ee1652a24ee852bca4ecc25b62d1e2a164deeaf"
OPTIMIZED = "02bcce5f1dc26cba90ef9dfcad2a46828ae3d5f803086298d119459ce4354ad2"
BUILD_ID = "c8f05ee37c839e2f"
ORIGINAL, REPLACEMENT, EDIT = 52359842170, 52369631509, 52376411287
DRIVERS = {
    ORIGINAL: ("1b85743d02f61b818797fda40c50857a6e84a1c0", "study"),
    REPLACEMENT: ("b80695eefafcb0f38fb0994c084ab75e69c56b4a", "recovery"),
    EDIT: ("5347da1a6dcb42fb9223a2d52348eacc1a9bb06c", "optimized-edit"),
}
EDIT_PHASES = ("launcher", "fetch-optimized", "restore-optimized", "release-baseline", "noop-optimized",
               "release-noop", "edit-stamp-optimized", "incremental-optimized", "release-edited",
               "restore-stamp-optimized")
ALL_BUILDS = (*BUILDS, "edit-stamp", "restore-stamp", "clean-before-proofs", "clean-before-optimized")


def attempt_for(run_id, n):
    # Only the disconnected first optimized worker was restarted. GitHub
    # lists the four previous successes under new job IDs in attempt 2.
    return 2 if run_id == EDIT and n == 1 else 1


def metadata(run_id, attempt):
    def api(suffix):
        data = subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/runs/{run_id}{suffix}"])
        return json.loads(data)
    run = api(f"/attempts/{attempt}")
    revision, name = DRIVERS[run_id]
    assert run["id"] == run_id and run["run_attempt"] == attempt and run["status"] == "completed"
    assert run["head_sha"] == revision and run["path"] == f".github/workflows/{name}.yml"
    assert run["head_repository"]["full_name"] == REPO and run["head_branch"] == "mchusma/runner-rattle"
    assert run["actor"]["login"] == "mchusma" and run["event"] == "push"
    assert run["triggering_actor"]["login"] == "mchusma"
    jobs = api(f"/attempts/{attempt}/jobs?per_page=100")
    assert jobs["total_count"] == len(jobs["jobs"])
    try:
        timing = api("/timing")
    except subprocess.CalledProcessError:
        timing = {}
    billed = {j["job_id"]: j["duration_ms"] for data in timing.get("billable", {}).values()
              for j in data.get("job_runs", [])}
    return run, jobs["jobs"], billed


def validate(folder, run_id, kind, n):
    opt = kind == "optimized-edit"
    s = load(folder / ("optimized.json" if opt else "summary.json"))
    rows = [json.loads(line) for line in read(folder / "phases.jsonl").splitlines()]
    result = validate_rows(s, rows, run_id, kind, n)
    result["rejected_controls"] = controls(s, rows, run_id, kind, n)
    if opt:
        for row in s["binaries"]:
            expected = "dev-probe" if row["mode"] == "edited" else "dev"
            assert read(folder / (row["mode"] + ".txt")).strip() == expected
    return result


def validate_rows(s, rows, run_id, kind, n):
    opt = kind == "optimized-edit"
    assert s["revision"] == DRIVERS[run_id][0] and s["app_revision"] == APP
    assert s["run"] == str(run_id) and not s["failures"] and s["finished_ns"] > s["started_ns"]
    assert s["flags"] == ["--jobs=3", "--sandbox_default_allow_network=false"]
    binaries = s["binaries"]
    if opt:
        assert s["verified"] is True and s["restored"] is True and s["sample"] == n
        assert s["seed_run"] == str(ORIGINAL) and s["seed"] == 5
        assert [row["mode"] for row in binaries] == ["baseline", "noop", "edited"]
        assert [row["build_id"] for row in binaries] == [BUILD_ID, BUILD_ID, "3ccecf5c418c289e"]
        assert OPTIMIZED == binaries[0]["sha256"] == binaries[1]["sha256"] != binaries[2]["sha256"]
    else:
        assert s["kind"] == kind and s["round"] == n and s["jobs"] == 3
        assert s["system"] == "x86_64" and s["compiler_sha256"] == COMPILER
        assert s["compiler_revision"] == TOOLCHAIN and s["bazel"] == "9.3.1"
        assert s["seed"] == (5 if kind == "warm" else None)
        assert [row["mode"] for row in binaries] == ["debug", "optimized"]
        assert [row["sha256"] for row in binaries] == [DEBUG, OPTIMIZED]
        assert all(row["build_id"] == BUILD_ID for row in binaries)
        if run_id == REPLACEMENT:
            assert s["steps"] == ["debug", "unit", "tests", "edit", "proof", "optimized", "validation"]
    phases = {}
    expected = EDIT_PHASES if opt else ALL_BUILDS
    for p in rows:
        assert p["revision"] == s["revision"] and p["app_revision"] == APP and p["run"] == str(run_id)
        assert p["attempt"] == str(attempt_for(run_id, n))
        assert int(p["round"]) == n and p["architecture"] == "x86_64"
        assert p["flavor"] == ("optimized-edit" if opt else "checked-study")
        assert p["cache"] == ("warm" if opt else kind) and p["cores"] == 4 and p["ram_kib"] > 0
        assert type(p["exit_code"]) is int and p["exit_code"] == 0
        name = p["phase"]
        if name in expected:
            assert name not in phases
            values = {field: p[field] for field in ("wall_s", "cpu_s", "max_process_rss_kib", "exit_code")}
            assert all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values.values())
            phases[name] = values
    assert set(phases) == set(expected)
    assert len({row["ram_kib"] for row in rows}) == 1
    return dict(binaries=binaries, phases=phases, seed=s["seed"], ram_kib=rows[0]["ram_kib"],
                architecture="x86_64", cores=4, flags=s["flags"])


def controls(header, rows, run_id, kind, n):
    """Challenge each valid measurement without changing the retained files."""
    opt = kind == "optimized-edit"
    key = "incremental-optimized" if opt else "proofs"
    chosen, = [p for p in rows if p["phase"] == key]
    others = [p for p in rows if p is not chosen]
    binaries = [dict(b) for b in header["binaries"]]
    binaries[0]["sha256"] = "0" * 64
    corrupt = [
        (dict(header, binaries=binaries), rows),
        (dict(header, app_revision="changed"), rows),
        (dict(header, seed=0), rows),
        (header, others),
        (header, [*rows, chosen]),
        (header, [*others, dict(chosen, exit_code=1)]),
        (header, [*others, dict(chosen, wall_s=float("nan"))]),
        (header, [*others, dict(chosen, round="6")]),
        (header, [*others, dict(chosen, attempt="0")]),
    ]
    for changed, phases in corrupt:
        try:
            validate_rows(changed, phases, run_id, kind, n)
        except AssertionError:
            continue
        raise RuntimeError("Invalid frozen measurement accepted")
    return len(corrupt)


def sample(metadata_by_run, kind, n):
    opt = kind == "optimized-edit"
    run_id = EDIT if opt else REPLACEMENT if kind == "cold" and n <= 2 else ORIGINAL
    attempt = attempt_for(run_id, n)
    run, jobs, billed = metadata_by_run[run_id, attempt]
    name = f"Restored optimized edit {n}" if opt else f"{kind} ({n}) / {kind}-{n}"
    job, = [j for j in jobs if j["name"] == name]
    assert job["run_attempt"] == attempt
    if attempt == 2:
        assert job["id"] == 162043720753
        original, = [j for j in metadata_by_run[EDIT, 1][1] if j["name"] == name]
        assert original["id"] == 162005469706 and original["conclusion"] == "failure"
    timings = job_data(job, run, billed)
    if kind != "cold":
        assert "Restore matching baseline" in timings
    artifact = f"optimized-edit-{n}-{attempt}" if opt else f"study-{kind}-{n}-1"
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["gh", "run", "download", str(run_id), "--repo", REPO,
                        "-n", artifact, "-D", tmp], check=True)
        result = validate(Path(tmp), run_id, kind, n)
    result.update(run=run_id, attempt=attempt, job=job["id"], artifact=artifact,
                  driver=run["head_sha"], timings=timings)
    return result


def collect():
    runs = {}
    results = dict(app=APP, compiler_sha256=COMPILER, inputs={}, groups={}, samples={}, rejected=[])
    for key in [(ORIGINAL, 1), (REPLACEMENT, 1), (EDIT, 1), (EDIT, 2)]:
        try:
            runs[key] = metadata(*key)
        except (AssertionError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
            results["rejected"].append(["metadata", *key, type(error).__name__])
    for (run_id, attempt), (run, jobs, _) in runs.items():
        results["inputs"][f"{run_id}/{attempt}"] = dict(revision=run["head_sha"], conclusion=run["conclusion"],
            jobs=[dict(name=j["name"], id=j["id"], conclusion=j["conclusion"]) for j in jobs
                  if attempt == 1 or j["id"] == 162043720753])
    for kind in ("cold", "warm", "optimized-edit"):
        data = results["samples"][kind] = {}
        for i in range(1, 6):
            try:
                data[i] = sample(runs, kind, i)
            except (AssertionError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
                results["rejected"].append([kind, i, type(error).__name__])
        if len(data) != 5:
            continue
        # The two replacement cold workers have a different observer. Keep
        # individual timings and label the mixed series explicitly.
        label = {"cold": "cold-with-two-observed-replacements",
                 "optimized-edit": "optimized-edit-with-one-replacement"}.get(kind, kind)
        group = results["groups"][label] = {}
        for phase in data[1]["phases"]:
            group[phase] = reduce_group([(i, row["phases"][phase]) for i, row in data.items()])
        group["job"] = reduce_group([(i, row["timings"]) for i, row in data.items()])
    return results


if __name__ == "__main__":
    if not __debug__ or os.getenv("GITHUB_ACTIONS") != "true":
        raise SystemExit("Use the guarded comparison job with assertions enabled")
    output = collect()
    Path("frozen-builds.json").write_text(json.dumps(output, indent=2) + "\n")
    for label, group in output["groups"].items():
        for phase, row in group.items():
            print(label, phase, row.get("wall_s", row.get("duration_s")))
    if output["rejected"]:
        raise SystemExit(f"Missing or invalid samples {output['rejected']}")
