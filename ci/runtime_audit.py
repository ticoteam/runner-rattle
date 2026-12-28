"""Audit complete runtime families from a failed development study, never certify the build."""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys

from report import LOADS, load, read, reduce_group, runtime

RUN = "52359842170"
APP = "5b4aea18445531a5493dec32e2b2fc0fa044c623"
DRIVER = "1b85743d02f61b818797fda40c50857a6e84a1c0"
ROLES = ("runner", "supervisor", "reapers", "providers", "hub")
SIZES = (1, 10, 30)


def check(row):
    assert row["run"] == RUN and row["app_revision"] == APP and row["revision"] == DRIVER
    assert type(row["exit_code"]) is int and row["exit_code"] == 0
    n = row["turns"]
    assert type(n) is int and (n, row["policy"]) in LOADS
    assert row["exact_hub_equality"] is True and row["checked_at_rest"] is True
    assert row["rows"] == 2012*n and row["deltas"] == 2000*n and row["uploads"] > 0
    fingerprint = []
    for category, count in (("first", n), ("control", 10*n)):
        for point in ("generated", "emitted", "committed"):
            name = category + "_" + point
            raw = row[name + "_raw_us"]
            assert type(raw) is list and len(raw) == row[name + "_samples"] == count, name
            assert all(type(v) in (int, float) and v >= 0 and math.isfinite(v) for v in raw)
            assert sorted(raw)[(95*count + 99)//100 - 1] == row[name + "_p95_us"], name
            fingerprint.append(tuple(raw))
    return tuple(fingerprint)


def controls(sample):
    for key, value in (("exit_code", 1), ("exact_hub_equality", 1), ("checked_at_rest", False),
                       ("control_emitted_samples", 30), ("first_generated_raw_us", []),
                       ("first_committed_p95_us", sample["first_committed_p95_us"] + 1),
                       ("rows", 60359), ("revision", "different")):
        try:
            check({**sample, key: value})
        except AssertionError:
            continue
        raise ValueError("accepted invalid " + key)
    try:
        reduce_group([(i, sample) for i in (1, 2, 3, 4, 4)])
    except ValueError:
        return
    raise ValueError("accepted duplicated round")


def audit(folder):
    if not __debug__:
        raise RuntimeError("audit requires assertions")
    meta = load(folder / "summary.json")
    assert (meta["run"], meta["app_revision"], meta["revision"]) == (RUN, APP, DRIVER)
    assert meta["compiler_sha256"] == "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
    assert meta["failures"] == [dict(phase="runtime-suite", status=1, round=1)]
    assert meta["binaries"] == [dict(mode="optimized", size=8368928, build_id="c8f05ee37c839e2f",
                                   sha256="02bcce5f1dc26cba90ef9dfcad2a46828ae3d5f803086298d119459ce4354ad2")]
    groups = defaultdict(list)
    runtime(folder, groups, DRIVER)
    outer = {f"http-{n}-{p}" for n, p in LOADS} | {f"overlap-{n}" for n in SIZES} | {"idle"}
    failed = []
    for line in read(folder / "phases.jsonl").splitlines():
        row = json.loads(line)
        if row["exit_code"]:
            failed.append((row["phase"], row["round"], row["exit_code"]))
        if row["phase"] in outer:
            assert row["run"] == RUN and row["revision"] == DRIVER and row["app_revision"] == APP
            assert row["architecture"] == "x86_64" and row["attempt"] == "1"
            groups["outer/" + row["phase"]].append((int(row["round"]), row))
    assert failed == [("voice-hints", "1", 1), ("runtime-suite", "1", 1)]
    expected = {"outer/" + key for key in outer} | {"startup"} | {f"overlap/{n}" for n in SIZES}
    expected |= {f"{mode}/{n}/{p}" for mode in ("sim", "wall") for n, p in LOADS}
    for name in ["idle"] + [f"http/{n}/{p}" for n, p in LOADS]:
        expected.update(name + suffix for suffix in ("", "/runner", "/adapter", "/hub"))
    assert set(groups) == expected, sorted(set(groups) ^ expected)
    seen = set()
    for n, p in LOADS:
        for _, row in groups[f"http/{n}/{p}"]:
            signature = check(row)
            assert signature not in seen
            seen.add(signature)
    for _, row in groups["idle"]:
        assert row["run"] == RUN and row["app_revision"] == APP and row["policy"] == "adaptive"
    for n in SIZES:
        for _, row in groups[f"overlap/{n}"]:
            assert row["app_revision"] == APP and row["exact"] is True
            assert all(type(row[k]) is int for k in ("starts", "completions", "concurrent"))
            for metric in ("pss_kib", "rss_kib"):
                # Sum at a single barrier before taking a median over five barriers.
                for label, parts in (("infrastructure", ROLES[:3]), ("all", ROLES)):
                    row[label + "_" + metric] = sum(row[part + "_" + metric] for part in parts)
    summary = {name: reduce_group(group) for name, group in groups.items()}
    controls(groups["http/30/fixed"][0][1])
    print("Verified", len(summary), "five-round groups, six raw timing families, nine negative controls")
    print("Original runtime job failed. Failed phases retained:", failed)
    return dict(run=RUN, revision=DRIVER, app_revision=APP, compiler_sha256=meta["compiler_sha256"],
                binaries=meta["binaries"], job="failure", failed=failed, groups=summary)


if __name__ == "__main__":
    result = audit(Path(sys.argv[1]))
    Path("a1-runtime.json").write_text(json.dumps(result, sort_keys=True, allow_nan=False) + "\n")
