"""Rules for comparing replay frames, and the alterations they must refuse.

The rules follow a_frame_matches_with_wildcards_only and unrepeatable in the
pinned hosts/replay.rs, and its REPLAY.md. They are data only: nothing here
starts a process, reads a login, writes a file or makes a recording. replay.py
applies them to frames written by the real host.

Two rules are deliberately narrower than the pin. A wildcard is an object put
in place by masked(), so a recorded "<any>" is ordinary text, and it accepts
only the kind of value the runner chooses there. The folder of a Codex
turn/start is compared exactly, because the harness supplies the recorded one.
"""
from copy import deepcopy
import json
import re


class Wildcard:
    def __init__(self, kind):
        self.kind = kind

    def accepts(self, value):
        return isinstance(value, self.kind) and value != ""


ANY = Wildcard(object)
TEXT = Wildcard(str)
TABLE = Wildcard(dict)

RECORDED = (
    "claude/auth-expired", "claude/compaction", "claude/fallback-replay", "claude/interrupt-mid-tool",
    "claude/steer-during-background", "claude/steer-mid-turn", "claude/subagent", "claude/turn",
    "codex/auth-rejected", "codex/limit-notice",
)


def matches(want, got):
    if isinstance(want, Wildcard):
        return want.accepts(got)
    # JSON true, 1 and 1.0 are three values. Python considers them equal.
    if type(want) is not type(got):
        return False
    if isinstance(want, dict):
        return want.keys() == got.keys() and all(matches(v, got[k]) for k, v in want.items())
    if isinstance(want, list):
        return len(want) == len(got) and all(matches(a, b) for a, b in zip(want, got))
    return want == got


def masked(provider, frame):
    """The recorded frame with wildcards for what the runner chooses afresh."""
    rule = deepcopy(frame)
    if provider == "claude":
        if "uuid" in rule:
            rule["uuid"] = TEXT
        elif rule.get("type") == "control_request":
            rule["request_id"] = TEXT
    elif provider == "codex" and rule.get("method") in ("thread/start", "thread/resume"):
        rule.setdefault("params", {}).update(cwd=TEXT, config=TABLE)
    return rule


def matcher_faults():
    """Labels of the matcher controls that gave the wrong answer."""
    nested = {"a": {"x": 1}, "b": [1, {"c": 2}]}
    table = [
        ("wildcard", {"a": ANY, "b": [1, {"c": 2}]}, nested, True),
        ("nested wildcard", {"a": {"x": ANY}, "b": [1, {"c": ANY}]}, nested, True),
        ("extra field", {"a": 1}, {"a": 1, "b": 2}, False),
        ("extra field beside wildcard", {"a": ANY}, {"a": 1, "b": 2}, False),
        ("missing field", {"a": 1, "b": 2}, {"a": 1}, False),
        ("missing wildcard field", {"a": ANY}, {}, False),
        ("renamed field", {"a": ANY}, {"b": 1}, False),
        ("null is not missing", {"a": None}, {}, False),
        ("short list", [1, 2], [1], False),
        ("long list", [1], [1, 2], False),
        ("list order", [1, 2], [2, 1], False),
        ("text", {"a": "x"}, {"a": "y"}, False),
        ("literal marker", {"a": "<any>"}, {"a": "y"}, False),
        ("marker from the runner", {"a": "x"}, {"a": "<any>"}, False),
        ("boolean and number", {"a": True}, {"a": 1}, False),
        ("number types", {"a": 1}, {"a": 1.0}, False),
        ("text and number", {"a": "1"}, {"a": 1}, False),
        ("empty list and object", {"a": []}, {"a": {}}, False),
        ("empty chosen text", TEXT, "", False),
        ("chosen text type", TEXT, 1, False),
        ("chosen table type", TABLE, [], False),
    ]
    return [label for label, want, got, answer in table if matches(want, got) is not answer]


def places(value, path=()):
    yield path, value
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, child in items:
        yield from places(child, path + (key,))


def wildcards(rule):
    return sorted(".".join(map(str, path)) for path, value in places(rule) if isinstance(value, Wildcard))


def edited(frame, path, change):
    frame = deepcopy(frame)
    parent = frame
    for key in path[:-1]:
        parent = parent[key]
    change(parent, path[-1])
    return frame


def replaced(frame, path, value):
    return edited(frame, path, lambda parent, key: parent.__setitem__(key, value))


def others(value):
    if isinstance(value, bool):
        return [not value, int(value)]
    if isinstance(value, int):
        return [value + 1, float(value)]
    if isinstance(value, str):
        return [value + "x", "<any>"]
    return [False]


def refused_edits(rule, frame):
    """Every single change to a matching frame that must stop it matching."""
    for path, value in places(rule):
        if path:
            yield edited(frame, path, lambda parent, key: parent.pop(key))
            if value is not None:
                yield replaced(frame, path, None)
        if isinstance(value, Wildcard):
            yield replaced(frame, path, 7)
        elif isinstance(value, dict):
            yield replaced(frame, path + ("unexpected",), None)
        elif isinstance(value, list):
            yield edited(frame, path, lambda parent, key: parent[key].append(None))
        else:
            for other in others(value):
                yield replaced(frame, path, other)


def accepted_edits(rule, frame):
    for path, value in places(rule):
        if isinstance(value, Wildcard):
            yield replaced(frame, path, {"fresh": True} if value.kind is dict else "fresh")


# Alterations of a complete recorded session. Each names the comparison that
# must refuse it, so an unrelated failure does not count as a refusal.
ALTERED = {
    "claude": ("text", "marker", "missing", "extra", "close", "event", "event_marker", "event_missing",
               "event_order", "event_id"),
    "codex": ("text", "marker", "missing", "extra", "order", "folder", "signal", "event", "event_marker",
              "event_missing", "event_order", "event_id"),
}


def alter(kind, provider, expected, rows):
    out = [n for n, row in enumerate(rows) if row["dir"] == "out"]
    last = rows[out[-1]]["frame"]
    events = expected["turns"][0]
    if kind in ("text", "marker"):
        block = (last["message"]["content"] if provider == "claude" else last["params"]["input"])[0]
        block["text"] = "<any>" if kind == "marker" else block["text"] + "x"
    elif kind == "missing":
        rows.pop(out[-1])
    elif kind == "extra":
        rows.insert(out[-1] + 1, deepcopy(rows[out[-1]]))
    elif kind == "order":
        a, b = out[1:3]
        rows[a], rows[b] = rows[b], rows[a]
    elif kind == "folder":
        last["params"]["cwd"] += "/other"
    elif kind == "number":
        rows[out[0]]["frame"]["params"]["capabilities"]["experimentalApi"] = 1
    elif kind in ("close", "signal"):
        at = next(n for n, row in enumerate(rows) if row["dir"] == kind)
        if kind == "close":
            rows.pop(at)
            return "closes"
        rows.insert(at + 1, deepcopy(rows[at]))
        return "signals"
    else:
        if kind == "event_missing":
            events.pop()
        elif kind == "event_order":
            events[0], events[-1] = events[-1], events[0]
        elif kind == "event_id":
            # Claude ids are left out. A provider's Codex id is not the runner's.
            events[0]["thread_id"] = "<runner>"
        else:
            events[-1]["kind"] = "<any>" if kind == "event_marker" else "other"
        return "events"
    return "outgoing"


def refresh(provider, rows):
    """Change only what the runner chooses. The replay must still pass."""
    if provider == "codex":
        for row in rows:
            if row["dir"] == "out" and row["frame"]["method"] in ("thread/start", "thread/resume"):
                row["frame"]["params"]["config"] = {"fresh": True}
        return
    ids = [row["frame"]["uuid"] for row in rows if row["dir"] == "out" and "uuid" in row["frame"]]
    text = json.dumps(rows)
    for n, key in enumerate(ids):
        text = text.replace(key, f"20000000-0000-4000-8000-{n:012}")
    rows[:] = json.loads(text)
    for row in rows:
        if row["dir"] == "out" and "request_id" in row["frame"]:
            row["frame"]["request_id"] = "fresh"


EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
LOGIN = re.compile(r"sk-(?:ant|proj)-[A-Za-z0-9_-]{8}|\bBearer [A-Za-z0-9]")
HOME = re.compile(r"(?<![\w.-])/(?:Users/|home/(?!user(?:/|\b)))")
ROWS = {
    "spawn": {}, "out": {"frame": dict}, "close": {}, "signal": {"signal": str},
    "exit": {"code": int, "stderr": str},
}


def shaped(value, fields):
    return set(value) == set(fields) and all(type(value[k]) is kind for k, kind in fields.items())


def private(value):
    for path, item in places(value):
        for text in [k for k in path[-1:] if isinstance(k, str)] + ([item] if isinstance(item, str) else []):
            if any(found != "user@example.com" for found in EMAIL.findall(text)):
                return "email address"
            if LOGIN.search(text):
                return "login value"
            if HOME.search(text):
                return "home folder"
    return None


def incoming(row):
    if shaped(row, {"dir": str, "frame": dict}):
        return True
    if not shaped(row, {"dir": str, "line": str}):
        return False
    try:
        json.loads(row["line"])
    except json.JSONDecodeError:
        return True
    return False


def defect(plan, expected, rows):
    """Why a recording may not be replayed, or None. Never echoes its content.

    This checks what record_replays leaves behind (pinned replay.rs:821)
    without running it: the documented files, a possible order at the process
    boundary, actions where the output has them, and nothing left unscrubbed.
    """
    if set(plan) != {"harness", "cli", "about", "source", "turns"} or plan["harness"] not in ("claude", "codex"):
        return "input fields"
    if not all(isinstance(plan[k], str) and plan[k] for k in ("cli", "about")):
        return "input fields"
    source = plan["source"]
    fields = {"real": bool, "recorded": str, "how": str}
    if "edited" in source:
        fields["edited"] = str
    if not shaped(source, fields) or not re.fullmatch(r"\d{4}-\d\d-\d\d", source["recorded"]):
        return "source"
    if not source["how"] or source.get("edited") == "":
        return "source"
    if set(expected) != {"turns", "after"} or not plan["turns"] or len(plan["turns"]) != len(expected["turns"]):
        return "turns"
    for turn, events in zip(plan["turns"], expected["turns"]):
        if not shaped(turn, {"prompt": str, "actions": list}):
            return "turns"
        wanted = []
        for action in turn["actions"]:
            kind = "steer" if "steer" in action else "interrupt"
            if not shaped(action, {kind: str if kind == "steer" else bool, "after_events": int}) or not action[kind]:
                return "action"
            wanted.append((action["after_events"], kind))
        if wanted != [(n, e["act"]) for n, e in enumerate(events) if "act" in e]:
            return "action position"
    live = closed = False
    spawned = 0
    chosen = []
    for row in rows:
        kind = row.get("dir")
        if not (incoming(row) if kind == "in" else kind in ROWS and shaped(row, {"dir": str, **ROWS[kind]})):
            return "transcript entry"
        if live == (kind == "spawn"):
            return "process order"
        if kind == "spawn":
            live, closed = True, False
            spawned += 1
        elif kind == "exit":
            live = False
        elif kind in ("close", "out"):
            if closed:
                return "write after close"
            closed = kind == "close"
        if kind == "out" and plan["harness"] == "claude":
            chosen.append(row["frame"].get("uuid", row["frame"].get("request_id")))
    if live or spawned != (len(plan["turns"]) if plan["harness"] == "claude" else 1):
        return "process order"
    if not all(TEXT.accepts(key) for key in chosen) or len(set(chosen)) != len(chosen):
        return "message ids"
    return private([plan, expected, rows])


def sample():
    def message(n, text):
        return dict(type="user", uuid=f"10000000-0000-4000-8000-{n:012}",
                    message=dict(role="user", content=[dict(type="text", text=text)]))

    plan = dict(harness="claude", cli="synthetic", about="a steer",
                source=dict(real=False, recorded="2026-01-01", how="written by hand"),
                turns=[dict(prompt="first", actions=[dict(steer="second", after_events=1)])])
    expected = dict(turns=[[dict(kind="status"), dict(act="steer", ok=True)]], after=[])
    rows = [dict(dir="spawn"), dict(dir="out", frame=message(1, "first")), dict(dir="in", line="not JSON"),
            dict(dir="out", frame=message(2, "second")), dict(dir="in", frame=dict(type="result")),
            dict(dir="close"), dict(dir="exit", code=0, stderr="mail user@example.com from /home/user/work")]
    return plan, expected, rows


def fixture_faults():
    """Labels of the synthetic recordings that defect() judged wrongly."""
    # Joined here so that no scanner takes the source for a real login.
    login = "sk-" + "ant-" + "synthetic"
    address = "person" + "@" + "fixture.invalid"
    table = [
        ("input fields", lambda p, e, r: p.pop("about")),
        ("input fields", lambda p, e, r: p.update(harness="other")),
        ("source", lambda p, e, r: p["source"].update(real="yes")),
        ("source", lambda p, e, r: p["source"].update(recorded="today")),
        ("source", lambda p, e, r: p["source"].update(edited="")),
        ("turns", lambda p, e, r: e["turns"].append([])),
        ("turns", lambda p, e, r: p["turns"][0].update(prompt=None)),
        ("action", lambda p, e, r: p["turns"][0]["actions"][0].update(interrupt=True)),
        ("action", lambda p, e, r: p["turns"][0]["actions"][0].update(after_events=True)),
        ("action position", lambda p, e, r: p["turns"][0]["actions"][0].update(after_events=0)),
        ("action position", lambda p, e, r: e["turns"][0].pop()),
        ("transcript entry", lambda p, e, r: r[1].update(dir="other")),
        ("transcript entry", lambda p, e, r: r[2].update(line="{}")),
        ("transcript entry", lambda p, e, r: r[6].update(code=False)),
        ("transcript entry", lambda p, e, r: r[4].update(note="extra")),
        ("process order", lambda p, e, r: r.pop(0)),
        ("process order", lambda p, e, r: r.pop()),
        ("process order", lambda p, e, r: r.insert(1, dict(dir="spawn"))),
        ("process order", lambda p, e, r: r.append(dict(dir="close"))),
        ("process order", lambda p, e, r: r.extend([dict(dir="spawn"), dict(dir="exit", code=0, stderr="")])),
        ("write after close", lambda p, e, r: r.insert(6, deepcopy(r[3]))),
        ("write after close", lambda p, e, r: r.insert(6, dict(dir="close"))),
        ("message ids", lambda p, e, r: r[3]["frame"].update(uuid=r[1]["frame"]["uuid"])),
        ("message ids", lambda p, e, r: r[1]["frame"].pop("uuid")),
        ("email address", lambda p, e, r: r[6].update(stderr="from " + address)),
        ("email address", lambda p, e, r: r[4]["frame"].update({address: 1})),
        ("login value", lambda p, e, r: r[4]["frame"].update(text="key " + login)),
        ("login value", lambda p, e, r: e["after"].append(dict(text=login))),
        ("home folder", lambda p, e, r: r[4]["frame"].update(cwd="/Users/person/work")),
        ("home folder", lambda p, e, r: p["turns"][0].update(prompt="read /home/person/file")),
    ]
    faults = [] if defect(*sample()) is None else ["valid sample"]
    for n, (reason, change) in enumerate(table):
        recording = sample()
        change(*recording)
        if defect(*recording) != reason:
            faults.append(f"{reason} #{n + 1}")
    return faults
