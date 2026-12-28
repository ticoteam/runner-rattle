"""Inventory public names and locations only. No checkout contents are executed."""
import bisect
import collections
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from source_tokens import code

PIN = "c4cf6bd11319fd042c6d2156ad8bdc991ba35327"
OUT = Path("inventory")
ROOT = Path(sys.argv[1]).resolve()
LINK = f"https://github.com/ticoteam/tico/blob/{PIN}/runner-rs/"
if ROOT.name != "runner-rs":
    raise SystemExit("expected the public runner-rs directory")


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT.parent), *args], text=True)


paths = [p.removeprefix("runner-rs/") for p in
         git("ls-tree", "-r", "--name-only", PIN, "runner-rs").splitlines()]
if "src/main.rs" not in paths or any(not re.fullmatch(r"[A-Za-z0-9_./+-]+", p) for p in paths):
    raise SystemExit("unexpected reference tree")
OUT.mkdir(exist_ok=True)


def read(path):
    return git("show", f"{PIN}:runner-rs/{path}")


def save(name, rows):
    with (OUT / (name + ".jsonl")).open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")


# Only assign a candidate area where a corresponding use or test exists.
# A per-feature match still needs review and a checked result.
AREAS = {
    "bot_files": ("src/bot_files.rt", "tests/repositories/files.py"),
    "regular_file": ("src/bot_files/regular.rt", "tests/repositories/files.py"),
    "faults": ("src/engine/faults.rt", "tests/outage.py"),
    "health": ("src/health.rt", "tests/health.py"),
    "isolation": ("src/isolation.rt", "tests/isolation/run.py"),
    "afterwatch": ("src/afterwatch.rt", "tests/afterwatch/run.py"),
    "accounts": ("src/accounts.rt", "tests/accounts/run.sh"),
    "diagnostics": ("src/engine/diagnostics.rt", "tests/flight/diagnostics.py"),
    "material": ("src/engine/material.rt", "tests/material/check.py"),
    "pacing": ("src/delivery.rt", "tests/delivery/test.sh"),
    "storage": ("src/state.rt", "tests/state/run.py"),
    "bench": ("src/delivery/workload.rt", "tests/delivery/run.sh"),
    "worktrees": ("src/worktrees.rt", "tests/worktrees/run.py"),
    "repositories": ("src/repositories/sync.rt", "tests/repositories/run.py"),
    "checkout_groups": ("src/repositories/groups.rt", "tests/repositories/run.py"),
    "repo_safety": ("src/repositories/safety.rt", "tests/repositories/run.py"),
    "rooms": ("src/worktrees/rooms.rt", "tests/worktrees/run.py"),
    "providers": ("src/providers.rt", "tests/providers/replay.py"),
    "models": ("src/lifecycle.rt", "tests/lifecycle/run.sh"),
    "lifecycle": ("src/lifecycle.rt", "tests/lifecycle/run.sh"),
    "events": ("src/events.rt", "tests/lifecycle/run.sh"),
    "cli": ("src/cli.rt", "tests/turn/check.py"),
    "manifest": ("src/manifest.rt", "tests/turn/check.py"),
    "turn": ("src/turn.rt", "tests/turn/check.py"),
    "engine": ("src/engine.rt", "tests/integration.py"),
    "wire": ("src/hub.rt", "tests/integration.py"),
    "services": ("src/services.rt", "tests/services/run.sh"),
    "flight": ("src/flight.rt", "tests/flight/check.py"),
    "redaction": ("src/flight/redaction.rt", "tests/flight/check.py"),
    "disk": ("src/disk.rt", "tests/disk/run.py"),
    "integrations": ("src/integrations.rt", "tests/integrations/check.py"),
}
NAMES = {
    "bot_files": "bot_files",
    "regular_file": "regular_file",
    "faults": "panics",
    "health": "idle_load perf",
    "isolation": "isolation sandbox",
    "afterwatch": "afterwatch",
    "accounts": "accounts login login_tests signin claude_login model_subscriptions subscription_refresh",
    "diagnostics": "run_diagnostics",
    "material": "company_skills warm env",
    "worktrees": "worktrees gitcred gittests session_sizes",
    "repositories": "repositories",
    "checkout_groups": "checkout_groups",
    "repo_safety": "repo_safety gitlocks gitrun safegit",
    "providers": "hosts agy_usage codex_plans model_exit",
    "models": "fv_trace",
    "lifecycle": "drain follow lease keeper",
    "events": "events",
    "cli": "cli_contract cli_compat main commands profiles config",
    "manifest": "manifest harness_tools",
    "turn": "prompt instructions sessions continuity turn_limits fallback goals playbook",
    "storage": "state",
    "wire": "wire client device_id",
    "engine": "runner execute drive lanes lock reap lines capture",
    "services": "jobs sidejobs files_publish watchers readiness readiness_extra declared_access job_probes fetchrepo inbox_rewrites job_repo fetch_fresh placement relays",
    "flight": "flight",
    "redaction": "redact",
    "disk": "disk_clean",
    "integrations": "browser browser_exit screen gateway_relay searches tool_relay mcp",
}
INDEX = {name: area for area, names in NAMES.items() for name in names.split()}

# These line numbers are stable only at PIN. Identifying an analogous fixture
# does not make the test a pass. Reviewed but uncovered cases stay explicit.
DISK_CASES = {
    "decide": {3233, 3242, 3268, 3294, 3921},
    "ordinary": {3318, 3462, 3515, 3552, 3601, 3783, 3853, 4162, 4321, 4489, 4691, 4864, 4933},
    "recheck": {3363, 3614, 4268, 4665},
    "daily": {3950, 4747},
    "migrated": {4880, 5349, 5382},
    "git_cases": {3400, 3424, 5140, 5261},
}
STATE_CASES = {
    "imported": {785, 829, 861, 1062},
    "active": {942, 980},
    "storage_guards": {1034},
}
REVIEWED = {
    "src/disk_clean.rs": DISK_CASES,
    "src/state.rs": STATE_CASES,
    "src/repositories.rs": {"names": {4015}, "independent": {3282, 3321, 3926}},
    "src/repo_safety.rs": {"gates": {268, 453, 648}},
    "src/gitlocks.rs": {"gates": {298, 344, 417, 545}},
    "src/checkout_groups.rs": {"groups": {787, 805, 833, 841, 869, 943, 971, 1015, 1039, 1054}},
}


def area(path, name=""):
    module = path.removeprefix("src/").split("/")[0].removesuffix(".rs")
    if module == "mail_retire":
        return "mail"
    if path == "src/main.rs":
        if name.startswith("worktree") or name == "git-credential":
            return "worktrees"
        if name.startswith("flight"):
            return "flight"
    if name == "upload_bench":
        return "bench"
    if module == "upload_pace" or (module == "runner" and name in {"flush", "post_events", "fitting"}):
        return "pacing"
    if "fv_trace" in path:
        return "models"
    if module == "sessions" and any(token in name for token in ("personal", "chat_copy", "copy_of", "room")):
        return "rooms"
    if path.startswith("harnesses/") and path.endswith(".toml"):
        return "manifest"
    if path.startswith("tests/fixtures/") and path.split("/")[2] in ("antigravity", "codex", "claude", "pi"):
        return "providers"
    return INDEX.get(module, "unknown")


def location(path, line=1, name=""):
    group = area(path, name)
    source, test = AREAS.get(group, ("", ""))
    return dict(reference=path, line=line, link=LINK + path + "#L" + str(line), area=group,
                candidate=source or None, test_candidate=test or None, checked_result="unknown",
                status=("omitted-fresh-install" if group == "mail" else
                        "candidate-only" if source else "unmapped"))


TEST = re.compile(r"#\s*\[\s*(?:[a-zA-Z_]\w*::)*test\b[^\]]*\]")
HEADER = re.compile(r"\s*(?:#\s*\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(\$?\w+)")
DECL = re.compile(r"\b(fn|enum|struct|trait|mod|const|static|type)\s+(\w+)")
CALL = re.compile(r"\b([a-zA-Z_]\w*)\s*(?:::\s*<[^;{}()]*>)?\s*\(")
GUARD = re.compile(r"\bcfg(?:_attr)?\s*!?\s*\(")
FLAG = re.compile(r'\b(target_(?:os|arch|env|family|vendor)|windows|unix)\b(?:\s*=\s*"([a-zA-Z0-9_-]+)")?')
files, tests, features, guards, gaps, manifests, cli = [], [], [], [], [], [], []
uses = collections.defaultdict(list)
special = collections.defaultdict(list)
ignored = 0


def keys(data, prefix=""):
    for key, value in data.items():
        full = prefix + key
        yield full
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                yield from keys(item, full + ".")


for path in paths:
    entry = location(path)
    entry["kind"] = ("fixture" if path.startswith("tests/fixtures/") else
                     "build" if path in {"build.rs", "Cargo.toml", "Cargo.lock"} else
                     "harness" if path.startswith("harnesses/") else
                     "source" if path.startswith("src/") else "metadata")
    files.append(entry)
    if path.endswith(".toml"):
        for key in sorted(set(keys(tomllib.loads(read(path))))):
            manifests.append(dict(location(path), key=key))
    if not path.endswith(".rs"):
        continue
    original = read(path)
    source = code(original)
    starts = [match.start() for match in re.finditer(r"\n", source)]

    def number(offset):
        return bisect.bisect_left(starts, offset) + 1

    entry["test_attributes"] = 0
    entry["test_names"] = 0
    test_offsets = set()
    for match in TEST.finditer(source):
        entry["test_attributes"] += 1
        header = HEADER.match(source, match.end())
        if not header:
            gaps.append(dict(location(path, number(match.start())), reason="unresolved-test-attribute"))
            continue
        name = header[1]
        test_offsets.add(header.start(1))
        row = location(path, number(header.start(1)), name)
        attributes = source[match.start():header.start(1)]
        before = source[max(0, match.start() - 500):match.start()]
        preceding = re.search(r"(?:#\s*\[[^\]]*\]\s*)+$", before)
        ignored_here = bool(re.search(r"#\s*\[\s*ignore\b", attributes + (preceding[0] if preceding else "")))
        ignored += int(ignored_here)
        row.update(name=name, ignored=ignored_here, asynchronous=bool(re.search(r"\basync\b", attributes)))
        row["related_scenario"] = None
        row["area_test_hint"] = row["test_candidate"]
        if row["status"] == "omitted-fresh-install":
            row["checked_result"] = "skipped"
        else:
            # A module link alone does not establish even partial coverage.
            row["status"] = "individual-gap" if row["candidate"] else "unmapped-gap"
            row["test_candidate"] = None
        if path in REVIEWED:
            cases = REVIEWED[path]
            fixture = next((fn for fn, lines in cases.items() if row["line"] in lines), None)
            row["related_scenario"] = fixture
            row["status"] = "partial-fixture" if fixture else "individual-gap"
            if fixture:
                row["test_candidate"] = row["area_test_hint"]
        if name.startswith("$"):
            gaps.append(dict(row, reason="macro-test-template"))
        tests.append(row)
        entry["test_names"] += 1
    for decl in DECL.finditer(source):
        kind, name = decl.groups()
        if decl.start(2) in test_offsets or name in {"fn", "mut", "as", "where"}:
            continue
        features.append(dict(location(path, number(decl.start()), name), symbol=name, kind=kind))
    for call in CALL.finditer(source):
        if not re.search(r"\bfn\s+$", source[max(0, call.start() - 20):call.start()]):
            uses[call[1]].append((path, number(call.start())))
    for match in GUARD.finditer(source):
        depth = 1
        end = match.end()
        while depth and end < len(source):
            depth += (source[end] == "(") - (source[end] == ")")
            end += 1
        for flag in FLAG.finditer(original, match.end(), end):
            condition, target = flag.groups()
            guards.append(dict(location(path, number(flag.start())), condition=condition,
                               target=target or condition, supported="unknown"))
    for match in re.finditer(r"\bFIXED\b|\bmail_retire\s*::\s*once\b", source):
        special["mail" if match[0].startswith("mail") else "fixed"].append(
            dict(reference=path, line=number(match.start())))
    if path == "src/main.rs":
        for match in re.finditer(r"^enum (Command|\w+Action) \{\n(.*?)^\}", source, re.M | re.S):
            parent = match[1].removesuffix("Action").lower()
            for action in re.finditer(r"^    ([A-Z]\w*)\b", match[2], re.M):
                name = re.sub(r"(?<!^)([A-Z])", r"-\1", action[1]).lower()
                full = name if parent == "command" else parent + " " + name
                cli.append(dict(location(path, number(match.start(2) + action.start()), full), command=full))

for feature in features:
    if feature["kind"] == "fn":
        callers = uses[feature["symbol"]]
        feature["lexical_call_count"] = len(callers)
        feature["sample_call_sites"] = [dict(reference=p, line=n) for p, n in callers[:3]]

for flag in ["--config", "--version", "--help", "--release", "--build-id", "gh"]:
    cli.append(dict(location("src/main.rs"), command=flag))
omissions = [
    dict(feature="legacy fixed 50 ms pacer", disposition="benchmark only",
         references=special["fixed"], candidate="src/delivery/workload.rt",
         test_candidate="tests/delivery/run.sh", checked_result="unknown"),
    dict(feature="obsolete one-time mail retirement", disposition="fresh-install omission",
         references=special["mail"], candidate=None, test_candidate=None, checked_result="skipped",
         upgrade_gap="Existing installations retain retired local mail data and connector artifacts."),
]
def unique(pairs):
    entries = {}
    for key, link in pairs:
        if key in entries:
            conflicts.append(f"{key} repeated inside {file}")
            continue
        entries[key] = link
    return entries


indexed = {f"{row['reference']}:{row['line']}": row for row in tests}
conflicts = []
for file in sorted(Path("ci/mappings").glob("*.json")):
    for key, link in json.loads(file.read_text(), object_pairs_hook=unique).items():
        row = indexed[key]
        if row["status"] == "omitted-fresh-install" or row.get("review_file"):
            conflicts.append(f"{key} in {file} conflicts with {row.get('review_file') or row['status']}")
            continue
        test, scenario = link
        where = Path(test)
        if (not test.startswith(("src/", "tests/", "ci/")) or ".." in where.parts
                or not where.is_file() or not scenario.strip()):
            raise ValueError(f"invalid fixture for {key}")
        row.update(status="partial-fixture", test_candidate=test,
                   related_scenario=scenario, review_file=file.as_posix())
if conflicts:
    raise ValueError("Conflicting reference assignments:\n" + "\n".join(conflicts))
test_gaps = [row for row in tests if row["status"] in ("individual-gap", "unmapped-gap")]
tables = dict(files=files, tests=tests, test_gaps=test_gaps, features=features, platforms=guards, manifests=manifests,
              cli=cli, omissions=omissions, extraction_gaps=gaps)
for name, rows in tables.items():
    save(name, rows)
summary = dict(reference=PIN, counts={k: len(v) for k, v in tables.items()},
               test_attributes=sum(row.get("test_attributes", 0) for row in files),
               ignored_tests=ignored, test_status=dict(collections.Counter(t["status"] for t in tests)),
               checked_passes=None)
(OUT / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
print(json.dumps(summary, sort_keys=True))
if not tests or not cli or not special["mail"] or not special["fixed"]:
    raise SystemExit("reference inventory incomplete")
