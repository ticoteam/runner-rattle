"""Report synchronized per-role measurements, one sample per revision and round."""
import json
import math
import os
from pathlib import Path
from statistics import median
import sys

APPS = {"earlier": "410aa47b24e79e8c6924c64a6e60b64467c88d6c",
        "current": "28ceb1fbf56ce0d7c81d02e3a0d8809264ecbe9f"}
DRIVER = "e733fb8eb599b1f6606a166840d36b7bd008f987"
RUN = "52389704982"
ROLES = ("runner", "supervisor", "reapers", "providers", "hub")
SCHEDULE = {"paced": (10, 9), "stream": (0, 8)}
ROUNDS = range(1, 7)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def metrics(item, revision, mode, size, number):
    assert item["app_revision"] == APPS[revision] and item["revision"] == DRIVER
    assert item["run"] == RUN and item["attempt"] == "1" and item["flavor"] == "managed-" + mode
    assert type(item["round"]) is int and item["round"] == number
    for key in ("turns", "concurrent", "starts", "completions"):
        assert type(item[key]) is int and item[key] == size
    assert item["provider"] == "pi" and item["exact"] is True
    assert type(item["exit_code"]) is int and item["exit_code"] == 0
    assert item["stream_deltas"] == 2000 * size
    assert (item["stream_cadence_ms"], item["stream_fragment_bytes"]) == SCHEDULE[mode]
    assert item["ticks_per_s"] > 0
    first, uploads, emission = (item[k] for k in ("stream_first_us", "stream_delta_uploads", "stream_emission"))
    assert len(first) == len(uploads) == len(emission) == size
    assert all(finite(t) for t in first) and all(type(n) is int and n >= 1 for n in uploads)
    floor = SCHEDULE[mode][0] * 1999 / 1000
    for row in emission:
        assert finite(row["elapsed_s"]) and row["elapsed_s"] >= floor and finite(row["max_late_us"])
        assert 0 <= row["at_least_one_interval_late"] <= 2000
    elapsed = item["stream_elapsed_s"]
    assert finite(elapsed) and elapsed > 0 and elapsed >= floor
    assert item["to_complete_s"] >= item["to_barrier_s"] + elapsed
    result = dict(stream_s=elapsed, deltas_per_s=2000 * size / elapsed,
                  first_p95_us=sorted(first)[(95 * size + 99) // 100 - 1],
                  delta_posts_per_turn=sum(uploads) / size,
                  late_writes=sum(r["at_least_one_interval_late"] for r in emission),
                  max_late_us=max(r["max_late_us"] for r in emission),
                  first_scan_ms=item["scan_ms"], second_scan_ms=item["stream_second_scan_ms"])
    for role in ROLES:
        values = item["stream_roles"][role]
        assert all(finite(values[key]) for key in ("user_s", "system_s", "pss_kib_after"))
        result[role + "_cpu_s"] = values["user_s"] + values["system_s"]
        result[role + "_pss_kib"] = values["pss_kib_after"]
    for unit in ("cpu_s", "pss_kib"):
        # Sum within a snapshot before computing any medians.
        result["runner_with_helpers_" + unit] = sum(result[r + "_" + unit] for r in ROLES[:3])
    return result


def spread(values):
    assert len(values) == len(ROUNDS)
    return dict(median=median(values), low=min(values), high=max(values), raw=values)


def collect(root):
    result = dict(run=RUN, driver=DRIVER, apps=APPS, groups={}, missing=[])
    for mode in SCHEDULE:
        for size in (1, 10, 30):
            pairs = []
            for number in ROUNDS:
                rows = {}
                for revision in APPS:
                    path = root / ("earlier" if revision == "earlier" else ".") / "measurements"
                    path /= f"{mode}-{size}-{number}.json"
                    try:
                        row = json.loads(path.read_text())
                        rows[revision] = metrics(row, revision, mode, size, number)
                    except (OSError, AssertionError, ValueError, TypeError, KeyError) as error:
                        result["missing"].append([mode, size, number, revision, type(error).__name__])
                if rows.keys() == APPS.keys():
                    pairs.append(rows)
            if len(pairs) != len(ROUNDS):
                continue
            group = result["groups"][f"{mode}-{size}"] = {}
            for key in pairs[0]["current"]:
                before = [row["earlier"][key] for row in pairs]
                after = [row["current"][key] for row in pairs]
                group[key] = dict(earlier=spread(before), current=spread(after),
                                  paired_change=spread([a - b for a, b in zip(after, before)]))
    return result


if __name__ == "__main__":
    if not __debug__ or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Requires a trusted measurement job with assertions enabled")
    data = collect(Path(sys.argv[1]))
    Path("stream-results.json").write_text(json.dumps(data, indent=2) + "\n")
    if data["missing"]:
        raise SystemExit(f"Invalid observations {data['missing']}")
    for name, group in data["groups"].items():
        print(name, "runner and helpers CPU seconds", group["runner_with_helpers_cpu_s"])
