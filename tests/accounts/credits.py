"""Claude usage windows and reset credits are projected without grant IDs."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
now = "2025-10-09T08:53:20+00:00"
soon, later = "2025-10-09T12:00:00Z", "2025-10-14T06:30:00Z"
week = dict(utilization=42.5, resets_at=later)
weekly = dict(used_percent=42.5, resets_at=later, reported_at=now)


def grant(id, left=1, **extra):
    # Every well-formed ID carries the marker that must never be printed.
    return dict(dict(id=f"omit-this-{id}", resets_left=left, usable_now=True), **extra)


def block(*grants, next="week", eligible=True):
    return dict(eligible=eligible, next_grant_id=f"omit-this-{next}", grants=grants)


def option(kind, count, expires=None):
    return dict(kind=kind, count=count, expires_at=expires)


def run(*events, **fixture):
    runtime = dict(dict(synthetic=True, installed=True, authenticated="ready"), **fixture)
    config = dict(runner_id="sim", synthetic_accounts=True, fixture_epoch_s=1760000000,
                  runtimes=dict(claude=runtime))
    result = subprocess.run([binary, "--accounts"], text=True, capture_output=True, check=True, timeout=10,
                            input=json.dumps(dict(config=config, events=events)) + "\n")
    assert "omit-this" not in result.stdout
    return json.loads(result.stdout)["states"]


def parse(*replies):
    rows = run(*[dict(dict(op="weekly", runtime="claude", synthetic=True), **reply) for reply in replies])
    return [row["actions"][0] for row in rows]


def credits(*blocks):
    rows = parse(*[dict(seven_day=week, cedar_ember=item) for item in blocks])
    assert all(row["state"] == "succeeded" and row["weekly"] == weekly for row in rows)
    return [row["reset_credits"] for row in rows]


def limit(percent, name=None, **extra):
    row = dict(kind="weekly", percent=percent, resets_at=later, **extra)
    return dict(row, scope=dict(model=dict(display_name=name))) if name else row


def windows():
    plain, short, high, low = parse(
        dict(seven_day=week, five_hour=None),
        dict(seven_day=week, five_hour=dict(utilization=3, resets_at=soon)),
        dict(seven_day=dict(utilization=120, resets_at=later)),
        dict(seven_day=dict(utilization=-5, resets_at=later)))
    assert plain == dict(state="succeeded", weekly=weekly, models=[], reset_credits=None)
    assert short["five_hour"] == dict(used_percent=3, resets_at=soon, reported_at=now)
    assert high["weekly"]["used_percent"] == 100 and low["weekly"]["used_percent"] == 0

    # A usable short window never stands in for a missing or unusable week.
    five = dict(utilization=3, resets_at=soon)
    bad = [None, {}, [], dict(utilization=42), dict(resets_at=later),
           *[dict(utilization=value, resets_at=later) for value in ("42", True, None)],
           *[dict(utilization=42, resets_at=value) for value in ("", None, 1760030000, "2" * 41)]]
    replies = [dict(five_hour=five), *[dict(seven_day=value, five_hour=five) for value in bad]]
    for reply, row in zip(replies, parse(*replies), strict=True):
        assert row == dict(state="failed"), reply
    for tag in (dict(), dict(synthetic=False), dict(synthetic="true")):
        event = dict(op="weekly", runtime="claude", seven_day=week, **tag)
        assert run(event)[0]["actions"][0] == dict(state="unavailable")


def models():
    kept, dropped, many = parse(
        dict(seven_day=week, limits=[limit(97, "Opus", is_active=True), limit(10, "Sonnet", is_active=False),
                                     limit(10)]),
        dict(seven_day=week, limits=[limit(10), limit(50, "Haiku", is_active=False), limit(97, "Opus")]),
        dict(seven_day=week, limits=[limit(1, "x" * 81), *[limit(n, f"Model {n}") for n in range(12)]]))
    assert kept["models"] == [dict(model="Opus", used_percent=97, resets_at=later)]
    assert kept["scoped_model"] == "Opus"
    # The first scoped limit is named even when its reading is not kept.
    assert dropped["scoped_model"] == "Haiku"
    assert [row["model"] for row in dropped["models"]] == ["Opus"]
    assert many["scoped_model"] == "Model 0"
    assert [row["model"] for row in many["models"]] == [f"Model {n}" for n in range(10)]


def grants():
    rows = [
        grant("week", 2, type="weekly", ends_at=later),
        grant("five", clears=["five_hour"], ends_at=None),
        grant("fable", gives_back_weekly=True, type="session"),
        grant("both", clears=["five_hour", "seven_day"], ends_at="2025-10-12T00:00:00+02:00"),
        grant("paused", 5, paused=True, type="weekly"),
        grant("waiting", 5, usable_now=False, type="weekly"),
        grant("ended", 5, type="weekly", ends_at="2025-10-09T08:53:20Z"),
        grant("bad-day", 5, type="weekly", ends_at="2026-02-30T10:00:00Z"),
        grant("spent", 0, type="session"),
        grant("negative", -1, type="weekly"),
        grant("text", "5", type="weekly"),
        dict(grant("name", 5, type="weekly"), id="BAD ID"),
        dict(grant("long", 5, type="weekly"), id="g" * 41),
    ]
    expiry = "2025-10-14T06:30:00+00:00"
    shown, paused, missing, ineligible, truthy, absent = credits(
        block(*rows), block(*rows, next="paused"), block(*rows, next="other"),
        block(*rows, eligible=False), block(*rows, eligible="true"), None)
    assert shown == dict(available=5, next_expires_at=expiry, options=[
        option("session", 1), option("weekly", 2, expiry), option("fable", 1),
        option("full", 1, "2025-10-11T22:00:00+00:00")])
    assert [paused, missing, ineligible, truthy, absent] == [None] * 5

    kinds = [(dict(type="session"), "session"), (dict(type="full"), "full"), (dict(), "full"),
             (dict(clears=[]), "full"), (dict(clears=["seven_day"]), "weekly"),
             (dict(type="unknown", clears=["five_hour"]), "session")]
    found = credits(*[block(grant("week", **extra)) for extra, _ in kinds])
    assert [row["options"][0]["kind"] for row in found] == [kind for _, kind in kinds]

    # An expiry that cannot be read is never treated as one that does not end.
    ends = ["", "2025-12-03", "2025-12-03 10:00:00Z", "2025-12-03T10:00:00", "2025-12-0\u0663T10:00:00Z",
            1764756000, False]
    assert credits(*[block(grant("week", type="weekly", ends_at=end)) for end in ends]) == [None] * len(ends)


def groups():
    early = grant("week", 600, type="weekly", ends_at="2025-10-12T00:00:00Z")
    late = grant("late", 600, type="weekly", ends_at="2025-10-20T00:00:00Z")
    same = grant("same", 5000, type="weekly", ends_at="2025-10-20T02:00:00+02:00")
    forever = grant("forever", type="weekly")
    expected = dict(available=2201, next_expires_at="2025-10-12T00:00:00+00:00", options=[
        option("weekly", 600, "2025-10-12T00:00:00+00:00"),
        option("weekly", 1600, "2025-10-20T00:00:00+00:00"), option("weekly", 1)])
    assert credits(block(early, late, same, forever), block(forever, same, late, early)) == [expected] * 2

    days = [grant(f"day-{day}", type="weekly", ends_at=f"2025-12-{day:02}T00:00:00Z") for day in range(1, 22)]
    crowd = [grant(f"row-{n}", type="weekly") for n in range(101)]
    daily, capped, beyond = credits(block(*days, next="day-1"), block(*crowd, next="row-0"),
                                    block(*crowd, next="row-100"))
    assert daily["available"] == 21 and [row["count"] for row in daily["options"]] == [1] * 21
    assert daily["options"] == sorted(daily["options"], key=lambda row: row["expires_at"])
    assert capped == dict(available=100, next_expires_at=None, options=[option("weekly", 100)])
    assert beyond is None


def edges():
    # A null utilization falls back to percent.
    row = parse(dict(seven_day=dict(utilization=None, percent=42.5, resets_at=later)))[0]
    assert row["weekly"] == weekly
    # A spent next grant still names the next expiry while others have resets.
    spent = grant("week", 0, type="weekly", ends_at=later)
    other, alone = credits(block(spent, grant("other", 3, type="session")), block(spent))
    assert other == dict(available=3, next_expires_at="2025-10-14T06:30:00+00:00", options=[option("session", 3)])
    assert alone is None
    same_id = block(spent, grant("week", 3, type="session"))
    assert credits(same_id) == [other]


fixture = dict(seven_day=week, five_hour=dict(utilization=3, resets_at=soon),
               limits=[limit(97, "omit-this-model")], cedar_ember=block(grant("week", type="weekly")))
expected = dict(weekly=weekly, five_hour=dict(used_percent=3, resets_at=soon, reported_at=now))
private = {"scoped_model", "reset_credits", "cedar_ember", "limits", "seven_day", "state"}


def readiness():
    def runtime(row):
        return row["readiness"]["runtimes"]["claude"]

    shown = runtime(run(dict(op="readiness"), **fixture)[0])
    assert {key: shown[key] for key in expected} == expected
    assert not private.intersection(shown)
    for extra in (dict(authenticated="missing"), dict(synthetic=False)):
        hidden = runtime(run(dict(op="readiness"), **dict(fixture, **extra))[0])
        assert not (private | set(expected)).intersection(hidden)


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            if self.reply(dict(subscription_accounts=True)):
                self.server.beats.append(body)
            return
        self.reply({})


def heartbeat(root, hub):
    hub.beats = []
    runtime = dict(fixture, synthetic=True, installed=True, authenticated="ready")
    (root / "runner.json").write_text(json.dumps(dict(
        runner_id="sim", synthetic_accounts=True, fixture_epoch_s=1760000000,
        url=f"http://127.0.0.1:{hub.server_port}", runtimes=dict(claude=runtime))))
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    with hub.run(args, "claude-usage") as worker:
        end = time.monotonic() + 15
        while True:
            rows = [beat["readiness"]["runtimes"]["claude"] for beat in list(hub.beats) if "readiness" in beat]
            found = next((row for row in rows if "weekly" in row), None)
            if found:
                break
            assert worker.poll() is None and time.monotonic() < end, "missing Claude usage"
            time.sleep(.03)
    for key, value in expected.items():
        # The supervised clock may already have moved past the fixture epoch.
        assert dict(found[key], reported_at=now) == value
    assert not private.intersection(found)
    assert "omit-this" not in json.dumps(hub.beats)


windows()
models()
grants()
groups()
edges()
readiness()
with tempfile.TemporaryDirectory(prefix="runner-rattle-credits-", dir="/tmp") as temp:
    with Fixture(("127.0.0.1", 0), Hub) as server:
        heartbeat(Path(temp), server)
print("Claude usage windows and reset credits were projected without grant IDs")
