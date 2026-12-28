"""One running process follows synthetic profile additions and removals."""
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
PROFILE = "extra"
KEYS = ("profiles", "default_profile", "bot_profiles")


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([] if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            # Only one heartbeat can be outstanding. Holding it separates
            # a claim's own refresh from the next report's refresh.
            permit = threading.Event()
            hub.beats.put((body, permit))
            while not permit.wait(.02) and not hub.opened.is_set():
                pass
            return self.reply(dict(subscription_accounts=True, turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            try:
                return self.reply(dict(attempt=hub.jobs.get_nowait()))
            except queue.Empty:
                return self.reply({})
        if self.path.endswith("/events"):
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        self.reply({})
        if self.path.endswith("/complete"):
            hub.finished.put((self.path.split("/")[-2], body))


claude = r"""
import json, sys
from pathlib import Path

def record(*values):
    with Path(__file__).with_name("trace").open("a") as trace:
        print(*values, file=trace)

def emit(**fields):
    print(json.dumps(fields), flush=True)

option = "--resume" if "--resume" in sys.argv else "--session-id"
session = sys.argv[sys.argv.index(option) + 1]
record("launch", option, session)
for line in sys.stdin:
    request = json.loads(line)
    name = request["message"]["content"][0]["text"]
    record(name)
    emit(type="system", subtype="init", session_id=session)
    emit(type="user", isReplay=True, uuid=request["uuid"])
    emit(type="result", result=name)
"""

login = """
import json, sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
assert sys.argv[1:] == ["status", "claude", "extra"]
assert Path.cwd() == root / "profiles/extra" and Path.home() == Path.cwd() / "claude"
email = (root / "fake/account").read_text()
print(json.dumps(dict(synthetic=True, loggedIn=True, email=email)))
"""

tool = """
import json
print(json.dumps(dict(synthetic=True, authenticated="missing", installed=True)))
"""


def exercise(root, hub):
    registration = root / "runner.json"
    fake = root / "fake"
    fake.mkdir()
    for name, source in dict(claude=claude, login=login, tool=tool).items():
        (fake / (name + ".py")).write_text(source)
    (fake / "account").write_text("first@example.test")
    hub.beats, hub.jobs, hub.finished = queue.Queue(), queue.Queue(), queue.Queue()
    hub.opened = threading.Event()
    held = None
    url = f"http://127.0.0.1:{hub.server_port}"
    command = [sys.executable, supervisor, "--root", root, "--binary", binary]

    def write(text):
        fresh = root / "edited.json"
        fresh.write_text(text)
        fresh.chmod(0o600)
        fresh.replace(registration)

    def report():
        """Release the held heartbeat, then hold and return the next one."""
        nonlocal held
        if held is not None:
            held.set()
        try:
            body, held = hub.beats.get(timeout=22)
        except queue.Empty:
            raise AssertionError("no further heartbeat") from None
        assert body["capacity"] == 1, "a live edit changed capacity"
        return {row["name"]: row["runtimes"]["claude"] for row in body.get("profiles", [])}

    def turn(case, **fields):
        hub.jobs.put(dict(id=case, bot="demo", prompt=case, config=dict(runtime="claude"),
                          lease_seconds=90, run_timings=True, run_timings_turn=True,
                          **dict(dict(thread_id="room"), **fields)))
        try:
            aid, result = hub.finished.get(timeout=9)
        except queue.Empty:
            raise AssertionError((case, "claim did not finish")) from None
        assert aid == case
        return result

    def completed(case, warm=False, **fields):
        result = turn(case, **fields)
        assert result["outcome"] == "completed" and result["text"] == case, (case, result["outcome"])
        assert result["timings"]["warm"] is warm, (case, "process reuse")

    def refused(case):
        result = turn(case, profile=PROFILE)
        assert result["outcome"] == "failed", case
        assert result["subscription_unavailable"] == dict(
            profile=PROFILE, runtime="claude", problem="Subscription profile is missing"), case

    def signed_in(email):
        # The new entry must be probed now, not after the previous pass's
        # one-minute interval.
        for _ in range(2):
            row = report()[PROFILE]
            if row["signed_in"]:
                assert row["account"]["email"] == email
                return
        raise AssertionError("the live profile was not probed")

    write(json.dumps(dict(runner_id="live", token="synthetic", url=url, projects_dir="projects",
                          capacity=1, keep_warm=True, synthetic_accounts=True,
                          runtimes=dict(claude=dict(probe="local", installed=True)))))
    with hub.run([*command, "run"], "live-profiles"):
        try:
            assert report() == {}
            assert report() == {}
            refused("absent")

            # The ordinary CLI writes while the runner is up. The claim sees
            # the entry before any heartbeat has reported it.
            subprocess.run([*command, "profile", "add", PROFILE],
                           check=True, timeout=8, capture_output=True)
            completed("added", profile=PROFILE)
            completed("warm", warm=True, profile=PROFILE)
            rows = report()
            assert list(rows) == [PROFILE]
            assert not rows[PROFILE]["signed_in"] and "account" not in rows[PROFILE]
            signed_in("first@example.test")
            saved = json.loads(registration.read_text())
            assert saved["default_profile"] == PROFILE

            # An unreadable edit keeps the last good entries on both paths.
            write("{")
            completed("damaged", profile=PROFILE)
            assert list(report()) == [PROFILE]

            # Only profile keys are live. The other edits must be ignored.
            edited = {key: value for key, value in saved.items() if key not in KEYS}
            edited.update(url="http://127.0.0.1:9", capacity=3)
            write(json.dumps(edited))
            refused("removed")
            completed("operator", thread_id="operator")
            assert report() == {}

            # Restore by a local bot choice. Its conversation can resume, but
            # neither the old process nor the old account may return.
            (fake / "account").write_text("second@example.test")
            # A profile read requires the running registration's original
            # hub identity. Keep the unrelated capacity edit in place.
            restored = dict(edited, url=url, profiles=saved["profiles"], bot_profiles=dict(demo=PROFILE))
            write(json.dumps(restored))
            completed("again")
            rows = report()
            assert list(rows) == [PROFILE]
            assert not rows[PROFILE]["signed_in"] and "account" not in rows[PROFILE]
            signed_in("second@example.test")
            assert json.loads(registration.read_text()) == restored
        finally:
            hub.opened.set()
    assert (fake / "trace").read_text().splitlines() == [
        "launch --session-id room", "added", "warm",
        "launch --resume room", "damaged",
        "launch --session-id operator", "operator",
        "launch --resume room", "again"]


with tempfile.TemporaryDirectory(prefix="runner-rattle-live-", dir="/tmp") as tmp:
    with Fixture(("127.0.0.1", 0), Hub) as server:
        exercise(Path(tmp), server)
print("One supervised process refreshed synthetic profiles for claims and heartbeats without stale reuse")
