"""Antigravity quota text reaches readiness as weekly and five-hour windows."""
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
unstarted = "1970-01-01T00:00:00Z"
soon, later = "2025-10-09T12:00:00Z", "2025-10-14T06:30:00Z"


def bucket(window, left, reset=later, id="gemini-sample", **extra):
    return dict(id=id, window=window, remaining_fraction=left, reset_time=reset, **extra)


def group(*buckets, name="Gemini Models"):
    return dict(name=name, buckets=buckets)


def printed(*groups, status="SUCCESS", command="usage"):
    data = dict(description="omit-this", groups=groups)
    return json.dumps(dict(status=status, command=dict(name=command, data=data)))


def reading(percent, reset=None):
    return dict(used_percent=percent, resets_at=reset, reported_at=now, status=None)


def run(*events, **fixture):
    runtime = dict(dict(synthetic=True, installed=True, authenticated="ready"), **fixture)
    config = dict(runner_id="sim", synthetic_accounts=True, fixture_epoch_s=1760000000,
                  runtimes=dict(antigravity=runtime))
    result = subprocess.run([binary, "--accounts"], text=True, capture_output=True, check=True, timeout=10,
                            input=json.dumps(dict(config=config, events=events)) + "\n")
    assert "omit-this" not in result.stdout
    return json.loads(result.stdout)["states"]


def parse(*outputs):
    rows = run(*[dict(op="weekly", runtime="antigravity", synthetic=True, agy_usage=text) for text in outputs])
    return [row["actions"][0] for row in rows]


mixed = "omit-this log line\n" + printed(
    group(bucket("weekly", .64), bucket("5h", .25, soon), bucket("weekly", .3, "2025-10-13T00:00:00Z")),
    group(bucket("weekly", 0, id="other-weekly"), bucket("5h", 0, id="other-5h"), name="Other Models"),
) + "\nomit-this trailer\n"
expected = dict(weekly=reading(70, "2025-10-13T00:00:00+00:00"),
                five_hour=reading(75, "2025-10-09T12:00:00+00:00"))


def windows():
    spent = printed(group(bucket("weekly", 0), bucket("5h", 1, unstarted, disabled=True)))
    idle = printed(group(bucket("5h", 1, unstarted)))
    both, week, short = parse(mixed, spent, idle)
    assert both == dict(expected, state="succeeded")
    assert week == dict(state="succeeded", weekly=reading(100, "2025-10-14T06:30:00+00:00"))
    assert short == dict(state="succeeded", five_hour=reading(0))


def selection():
    # An equal bucket does not replace the first reset. Either a Gemini group
    # name or a Gemini bucket ID is enough.
    tied = printed(group(bucket("weekly", .5, soon), bucket("weekly", .5, later), bucket("weekly", .9)))
    named = printed(group(bucket("weekly", .4, id="sample"), name="  GEMINI sample"),
                    group(bucket("5h", .2, id="gemini-5h"), name="Other"))
    offset = printed(group(bucket("weekly", .5, "2025-10-14T08:30:00.25+02:00")))
    first, second, third = parse(tied, named, offset)
    assert first["weekly"] == reading(50, "2025-10-09T12:00:00+00:00")
    assert second["weekly"]["used_percent"] == 60 and second["five_hour"]["used_percent"] == 80
    assert third["weekly"]["resets_at"] == "2025-10-14T06:30:00+00:00"
    fractions = [(1, 0), (.996, 0), (.994, 1), (.333, 67), (.125, 88), (.004, 100), (0, 100)]
    rows = parse(*[printed(group(bucket("weekly", left))) for left, _ in fractions])
    assert [row["weekly"]["used_percent"] for row in rows] == [used for _, used in fractions]
    for row in parse(*[printed(group(bucket("weekly", .5, reset)))
                       for reset in (None, "", "soon", "2025-02-30T00:00:00Z", 1760030000)]):
        assert row["weekly"] == reading(50)


def invalid():
    good = printed(group(bucket("weekly", .5)))
    bad = [bucket("weekly", left) for left in (1.5, -.01, "0.5", None, True, [])]
    outputs = ["", "Error: sign in first", printed(status="ERROR"), good[:-1],
               json.dumps(dict(status="ERROR", error="omit-this")), "[" + good + "]",
               printed(group(bucket("weekly", .5)), command="models"),
               printed(group(bucket("weekly", .5)), status="success"),
               printed(group(bucket("daily", .5), bucket("monthly", .5), bucket(10080, .5))),
               printed(group(dict(id="gemini-weekly", window="weekly"))),
               printed(group(bucket("weekly", .5, disabled=True))),
               printed(group(bucket("weekly", .5, id="other"), name="Other Models")),
               json.dumps(json.loads(good), indent=1),
               good.replace("0.5", "1e400"), good.replace("0.5", "NaN"),
               good + " " * (1 << 20), None, dict(groups=[]),
               *[printed(group(row)) for row in bad]]
    assert good.count("0.5") == 1
    for text, row in zip(outputs, parse(*outputs), strict=True):
        assert row == dict(state="unavailable"), str(text)[:200]
    # One unusable bucket or an earlier failure does not hide a usable reading.
    rows = parse(printed(group(*bad, bucket("daily", 0), bucket("weekly", .5))),
                 printed(status="ERROR") + "\n{broken\n" + good,
                 good + "\n" + printed(group(bucket("weekly", 0))))
    assert [row["weekly"]["used_percent"] for row in rows] == [50, 50, 50]
    rows = run(dict(op="weekly", runtime="antigravity", agy_usage=good),
               dict(op="weekly", runtime="antigravity", synthetic="true", agy_usage=good),
               dict(op="weekly", runtime="claude", synthetic=True, agy_usage=good))
    assert [row["actions"][0] for row in rows] == [dict(state="unavailable")] * 3


def readiness():
    def runtime(row):
        return row["readiness"]["runtimes"]["antigravity"]

    shown, _, forgotten = run(dict(op="readiness"), dict(op="forget", runtime="antigravity"),
                              dict(op="readiness"), agy_usage=mixed)
    assert {key: runtime(shown)[key] for key in expected} == expected
    assert not {"agy_usage", "state"}.intersection(runtime(shown))
    hidden = [forgotten, *run(dict(op="readiness"), agy_usage=mixed, authenticated="missing"),
              *run(dict(op="readiness"), agy_usage=mixed, synthetic=False),
              *run(dict(op="readiness"), agy_usage="omit-this")]
    for row in hidden:
        assert not set(expected).intersection(runtime(row))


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
    runtime = dict(synthetic=True, installed=True, authenticated="ready", agy_usage=mixed)
    (root / "runner.json").write_text(json.dumps(dict(
        runner_id="sim", synthetic_accounts=True, fixture_epoch_s=1760000000,
        url=f"http://127.0.0.1:{hub.server_port}", runtimes=dict(antigravity=runtime))))
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    with hub.run(args, "agy-usage") as worker:
        end = time.monotonic() + 15
        while True:
            rows = [beat["readiness"]["runtimes"]["antigravity"] for beat in list(hub.beats) if "readiness" in beat]
            found = next((row for row in rows if "weekly" in row), None)
            if found:
                break
            assert worker.poll() is None and time.monotonic() < end, "missing Antigravity usage"
            time.sleep(.03)
    for key, value in expected.items():
        # The supervised clock may already have moved past the fixture epoch.
        assert dict(found[key], reported_at=now) == value
    assert "omit-this" not in json.dumps(hub.beats)


windows()
selection()
invalid()
readiness()
with tempfile.TemporaryDirectory(prefix="runner-rattle-agy-", dir="/tmp") as temp:
    with Fixture(("127.0.0.1", 0), Hub) as server:
        heartbeat(Path(temp), server)
print("Antigravity weekly and five-hour quotas reached readiness without provider text")
