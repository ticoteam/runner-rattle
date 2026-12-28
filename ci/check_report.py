"""Synthetic rejection and reduction controls. None are observations."""
from pathlib import Path
import json
import os
import tempfile
import report

assert __debug__ and os.environ.get("GITHUB_ACTIONS") == "true"
sha, run = os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"]
info = dict(head_sha=sha, run_attempt=1, created_at="2026-01-01T00:00:00Z", html_url="fixture")
jobs = []


def emit(path, **row):
    with path.open("a") as out:
        out.write(json.dumps(row) + "\n")


def worker(kind, index):
    label = f"{kind}-{index}"
    folder = Path("samples") / f"study-{label}-1"
    folder.mkdir(parents=True)
    times = dict(started_at="2026-01-01T00:00:12Z", completed_at="2026-01-01T00:00:18Z", conclusion="success")
    steps = ["Restore pinned compiler"]
    if label == "cold-1":
        steps.append("Save first cold worker outputs")
    if kind == "warm":
        steps.append("Restore matching baseline")
    jobs.append(dict(name=f"{kind} / {label}", id=len(jobs), created_at="2026-01-01T00:00:10Z",
                     steps=[dict(name=s, **times) for s in steps], labels=["ubuntu-24.04"], **times))
    emit(folder / "summary.json", revision=sha, system="x86_64", run=run, kind=kind, round=index,
         compiler_sha256="dummy", binaries=[dict(mode=m, size=1, build_id="a") for m in ("debug", "optimized")])
    phase = folder / "phases.jsonl"
    common = dict(exit_code=0, revision=sha, flavor="checked-study", cache=kind)
    if kind != "runtime":
        for build in report.BUILDS:
            emit(phase, **common, phase=build, round=str(index), wall_s=index * 0.5)
        return
    for r in range(1, 6):
        for n in (1, 10, 30):
            emit(phase, **common, phase=f"overlap-{n}", round=str(r))
            mem = {p+"_"+m+"_kib": 1 for m in ("pss", "rss")
                   for p in ("runner", "providers", "supervisor", "reapers", "hub")}
            emit(folder / f"overlap-{n}-{r}.json", **common, **mem, turns=n, round=r, provider="pi",
                 starts=n, concurrent=n, completions=n, events=n*5, exact=True)
        emit(folder / "pacer.jsonl", mode="startup", round=r, elapsed_us=1)
        for size, policy in report.LOADS + [(0, "adaptive")]:
            for mode in ("sim", "wall") if size else ():
                emit(folder / "pacer.jsonl", mode=mode, round=r, turns=size, policy=policy, elapsed_us=1)
            emit(phase, **common, phase=f"http-{size}-{policy}" if size else "idle", round=str(r))
            emit(folder / f"elapsed-{size}-{policy}-{r}.json", **common, turns=size, round=r, policy=policy,
                 exact_hub_equality=True, checked_at_rest=True, idle_s=60, beats=1, claims=1,
                 first_generated_samples=size, control_generated_samples=10*size, rows=2012*size,
                 deltas=2000*size, runner={}, adapter={}, hub={})


with tempfile.TemporaryDirectory() as directory:
    os.chdir(directory)
    for kind in ("cold", "warm"):
        for i in range(1, 6):
            worker(kind, i)
    worker("runtime", 1)
    result = report.collect(info, jobs, {})
    assert not result["errors"] and "INCOMPLETE" not in report.render(result)
    assert result["groups"]["cold/noop"]["wall_s"]["median"] == 1.5
    assert result["groups"]["warm/job"]["created_to_start_s"]["median"] == 2
    jobs[0]["conclusion"] = "skipped"
    (Path("samples") / "study-runtime-1-1" / "elapsed-30-adaptive-2.json").unlink()
    (Path("samples") / "study-runtime-1-1" / "overlap-10-3.json").unlink()
    bad = report.collect(info, jobs, {})
    assert bad["errors"] and "INCOMPLETE" in report.render(bad)
    assert "cold/noop" not in bad["groups"] and "http/30/adaptive" not in bad["groups"]
    assert "overlap/10" not in bad["groups"]
    for rows in ([(1, {})] * 5, [(i, {"exit_code": i == 3}) for i in range(1, 6)]):
        try:
            report.reduce_group(rows)
        except ValueError:
            continue
        raise AssertionError("accepted invalid group")
print("Synthetic report controls passed. No measurements from these fixtures.")


def dependency_checks():
    """Exercise only the scheduling decisions. No sampled output is produced."""
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as scratch, patch.dict(
            os.environ, RUNNER_TEMP=scratch, CACHE_STATE="cold", STUDY_ROUND="1"):
        os.chdir(scratch)
        import study
        order = []

        def inject(label, *args, **kwargs):
            order.append(label)
            return 42 if label in refusals else 0

        def edit(_):
            order.append("edit")

        def sample(path, mode):
            return {"mode": mode, "build_id": "control"}

        with patch.object(study, "run", inject), patch.object(study, "inspect", sample), \
                patch.object(study, "behavior_edit", edit):
            for refusals, included, excluded in (
                ({"unit", "suite", "proofs"}, {"suite", "edit", "optimized-suite"}, set()),
                ({"clean-debug"}, {"unit", "proofs", "optimized-suite"}, {"suite", "edit", "noop"}),
                ({"clean-optimized"}, {"suite", "unit", "edit", "proofs"}, {"optimized-suite"}),
                ({"compile-reaper"}, {"clean-debug", "proofs", "clean-optimized"}, {"suite", "optimized-suite"}),
            ):
                order.clear()
                study.failures.clear()
                study.binaries.clear()
                study.summary = {}
                for step in study.parts:
                    study.profile(step)
                assert included <= set(order) and excluded.isdisjoint(order)
                assert {f["phase"] for f in study.failures} == refusals
            refusals = {"runtime-suite", "overlap-1", "http-10-fixed"}
            order.clear()
            study.failures.clear()
            study.runtime()
            assert order.count("idle") == order.count("overlap-30") == order.count("http-30-adaptive") == 5
            assert len(study.failures) == 11 and all(f["status"] == 42 for f in study.failures)
            assert all(f["round"] in range(1, 6) for f in study.failures)
        print("Study scheduling preserved independent phases and retained injected failures.")


dependency_checks()
