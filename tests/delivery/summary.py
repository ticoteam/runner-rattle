"""Summarize complete measurement groups. Preserve raw rows in the job output."""
import collections
import json
import statistics
import sys

groups = collections.defaultdict(list)
with open(sys.argv[1], encoding="utf-8") as samples:
    for line in samples:
        row = json.loads(line)
        groups[row["mode"], row.get("turns"), row.get("policy")].append(row)
expected = int(sys.argv[2])
for (mode, turns, policy), rows in groups.items():
    if sorted(row["round"] for row in rows) != list(range(1, expected + 1)):
        raise ValueError("incomplete or duplicated rounds")
    result = dict(summary="median", mode=mode, turns=turns, policy=policy, rounds=expected)
    for key in rows[0]:
        if key in ("round", "turns") or not isinstance(rows[0][key], (int, float)):
            continue
        values = [row[key] for row in rows]
        result[key] = statistics.median(values)
        result[key + "_range"] = [min(values), max(values)]
    print(json.dumps(result, sort_keys=True))
