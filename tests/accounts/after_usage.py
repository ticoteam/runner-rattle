"""A slow plan usage read must neither block a later turn nor share its home."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time

assert __debug__
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

PROVIDER = r'''
import json, sys

def answer(method, **reply):
    row = json.loads(sys.stdin.readline())
    assert row["method"] == method
    print(json.dumps(dict(id=row["id"], result=reply)), flush=True)

answer("initialize")
answer("authenticate")
answer("session/new", sessionId="example")
answer("session/prompt", stopReason="end_turn", usage=dict(inputTokens=7, outputTokens=2))
sys.stdin.read()
'''

READER = r'''
import json, os, subprocess, sys, time
from pathlib import Path
root = Path(__file__).resolve().parents[1]
assert sys.argv[1:] == ["--log-file", "usage.log", "usage", "--json"]
assert not any(name.startswith(("GOOGLE_", "GEMINI_")) for name in os.environ)
assert os.environ["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
home = Path.cwd()
assert home == Path(os.environ["HOME"]) and home.parent == root / "state-quota/agy-scratch"
assert home.stat().st_mode & 0o777 == 0o700
marker = home / "fixture-plan"
assert marker.stat().st_mode & 0o777 == 0o600 and marker.stat().st_nlink == 1
plan = json.loads(marker.read_text())
assert plan["revision"] == 4
with (root / "reads").open("a") as trace:
    print(plan["id"], home.name, file=trace)
if plan["id"] == "slow":
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(90)"], start_new_session=True)
    (root / "helper").write_text(str(helper.pid))
    time.sleep(90)
else:
    assert plan["id"] == "fresh"
    old = (root / "reads").read_text().splitlines()[0].split()[1]
    assert old != home.name and not (home.parent / old).exists()
    assert not Path("/proc", (root / "helper").read_text()).exists()
    buckets = [dict(id="gemini-sample", window=kind, remaining_fraction=left,
                    reset_time="2099-02-01T12:00:00Z") for kind, left in [("weekly", .7), ("5h", .2)]]
    data = dict(description="private-usage-fixture", groups=[dict(name="Gemini", buckets=buckets)])
    print(json.dumps(dict(status="SUCCESS", command=dict(name="usage", data=data))))
'''


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([])

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert "private-usage-fixture" not in json.dumps(body)
        if self.path.endswith("/runners/heartbeat"):
            hub.readings.append(body.get("readiness", {}).get("runtimes", {}).get("antigravity", {}))
            return self.reply(dict(subscription_accounts=True, subscription_usage_sources=True,
                                   subscription_usage_attempts=True, turns_at_once=1))
        if self.path.endswith("/jobs/claim") and len(hub.completed) == hub.offered < 3:
            if hub.offered and not (hub.root / "helper").exists():
                return self.reply({})
            hub.offered += 1
            hub.trace.append(("claim", hub.offered, round(time.monotonic() - hub.start, 3)))
            plan = dict(id="slow" if hub.offered < 3 else "fresh", revision=4,
                        kind="antigravity_login", runtime="antigravity", synthetic=True)
            return self.reply(dict(attempt=dict(id=f"a{hub.offered}", bot=f"bot{hub.offered}",
                                                 prompt="fixture", lease_seconds=90,
                                                 config=dict(runtime="antigravity"), synthetic_subscription=plan)))
        if self.path.endswith("/events"):
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            assert body["outcome"] == "completed", body
            aid = self.path.split("/")[-2]
            hub.trace.append(("completion", aid, round(time.monotonic() - hub.start, 3)))
            if aid == "a2":
                hub.overlap = Path("/proc", (hub.root / "helper").read_text()).exists()
            hub.completed.append(aid)
        self.reply({})


def exercise(root, hub):
    hub.root, hub.readings, hub.offered, hub.completed = root, [], 0, []
    hub.overlap, hub.trace, hub.start = False, [], time.monotonic()
    fake = root / "fake"
    fake.mkdir()
    (fake / "antigravity.py").write_text(PROVIDER)
    (fake / "agy_usage.py").write_text(READER)
    config = dict(runner_id="quota", token="synthetic", projects_dir="projects", capacity=1,
                  synthetic_accounts=True, synthetic_agy_usage=True, synthetic_agy_timeout_ms=12000,
                  runtimes=dict(antigravity=dict(synthetic=True, installed=True, authenticated="ready")),
                  url=f"http://127.0.0.1:{hub.server_port}")
    (root / "runner.json").write_text(json.dumps(config))
    supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
    env = dict(os.environ, GOOGLE_FAKE_SIGNAL="absent", GEMINI_FAKE_SIGNAL="absent")
    with hub.run([sys.executable, supervisor, "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"],
                 "plan-usage", env=env) as proc:
        deadline = time.monotonic() + 32
        while not any("weekly" in r for r in hub.readings):
            assert time.monotonic() < deadline and proc.poll() is None, (hub.trace, hub.overlap)
            time.sleep(.03)
    assert hub.completed == ["a1", "a2", "a3"]
    print("Usage reader timeline in seconds", hub.trace)
    assert hub.overlap, "turn waited for read"
    assert [line.split()[0] for line in (root / "reads").read_text().splitlines()] == ["slow", "fresh"]
    assert not list((root / "state-quota/agy-scratch").iterdir())
    row = next(r for r in hub.readings if "weekly" in r)
    for key, used in (("weekly", 30), ("five_hour", 80)):
        assert row[key]["used_percent"] == used
        assert row[key]["origin"] == "subscription" and row[key]["subscription_id"] == "fresh"
        assert row[key]["attempt_id"] == "a3"


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp, Fixture(("127.0.0.1", 0), Hub) as hub:
    exercise(Path(temp), hub)
print("Antigravity plan usage: serialized private reads, timeout tree reaped, concurrent turn and scoped heartbeat")
