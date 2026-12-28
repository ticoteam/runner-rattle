"""Synthetic policy inputs and loopback idle exit. No privilege changes."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS))
from fixture_calls import record as record_call
from restart import Endpoint
from sweep import sweep_decisions, sweep_groups


def request(op, **fields):
    value = json.dumps(dict(op=op, **fields))
    return json.loads(subprocess.check_output([sys.argv[1], "--isolation"],
        text=True, input=value + "\n", timeout=10))


def sandbox():
    schedule = [dict(activity=state, at_ms=ms) for state, ms in (
        ("idle", 0), ("idle", 4999), ("busy", 5000), ("idle", 5100),
        ("settling", 10100), ("idle", 10101))]
    result = request("sandbox", idle_secs="5", events=schedule, restart_code="75",
                     runtime=" gViSor ", chrome_flags="--headless", systemd_entry="directory")
    assert result["sleep"] == [False]*5 + [True]
    assert result["systemd_booted"] and result["restart_code"] == 75
    assert result["chrome_flags"] == "--headless --no-sandbox"
    duplicate = request("sandbox", runtime="gvisor", chrome_flags=result["chrome_flags"])
    assert duplicate["chrome_flags"] == result["chrome_flags"]
    for invalid in ("", "0", "-2", "not-numeric"):
        denied = request("sandbox", idle_secs=invalid, events=schedule, restart_code=invalid,
                         runtime="native", chrome_flags="--headless", systemd_entry="link")
        assert not any(denied["sleep"]) and not denied["restart_code"] and not denied["systemd_booted"]
        assert denied["chrome_flags"] == "--headless"
    assert request("sandbox", restart_code=125)["restart_code"] == 125
    assert request("sandbox", restart_code=126)["restart_code"] == 0


def identity():
    for uid in ("", "bad", "-1", "0", "501", str(2**32)):
        row = request("identity", uid=uid, euid=501)
        assert not row["isolated"] and row["state_mode"] == 0o700
    assert not request("identity", uid=10003, gid="-1", euid=10002)["isolated"]
    assert request("identity", uid=10003, euid=10002)["gid"] == 10003
    grants = {"10160": [20004, 20002, 20004]}
    row = request("identity", uid=10160, gid="10002", euid=10002, grants=grants,
                  state_entries=dict(bin="directory", mirrors="directory", tmp="directory",
                                     database="file", link="link"))
    assert row["umask"] == 2 and row["state_mode"] == 0o711
    assert row["ambient_caps"] == row["inherited_caps"] == []
    assert row["groups"] == [10002, 20002, 20004]
    assert row["entries"] == dict(bin=0o755, tmp=0o700, database=0o600)
    assert not request("identity", uid=10161, gid=10002, grants=grants)["groups"]


def leases():
    for invalid in ("", "10099-10100", "10100-10164", "10101-10100", "10100", "10100-10101-10102"):
        assert request("leases", range=invalid)["op"] == "invalid_range"
    result = request("leases", range="10100-10163", actions=[dict(op="take")]*65)
    assert len(result["held"]) == 64 and result["actions"][-1]["error"]
    steps = [
        dict(op="take", groups=[20010]), dict(op="take", prepare_failed=True),
        dict(op="release", uid=10101, permit_reuse=True), dict(op="take"),
        dict(op="release", uid=10101), dict(op="take"),
        dict(op="release", uid=10103, permit_reuse=True, cleanup_failed=True), dict(op="take"),
    ]
    result = request("leases", range="10100-10103", gid=10002, quarantined=[10100], actions=steps)
    assert result["actions"][0] == dict(uid=10101, groups=[10002, 20010])
    assert result["actions"][3] == dict(uid=10101, groups=[])
    assert result["actions"][-1]["error"] and not result["held"]
    assert result["quarantined"] == [10100, 10101, 10102, 10103]


def adoption():
    def inode(n, kind="file", **extra):
        return dict(inode=n, kind=kind, owner="supervisor", **extra)

    tree = inode(1, "directory", replaced_by=40, entries=[
        inode(2, "directory", entries=[inode(9)]), inode(3),
        inode(4, "link", entries=[inode(10)]), inode(5, links=2),
        inode(6, "fifo"), inode(7, ancestor_link=True), inode(8, unreadable=True)])
    result = request("adopt", roots=[tree, tree], limit=3)
    assert result["adopted"] == [1, 2, 3] and result["pending"] == [4, 5, 6, 7, 8, 9]
    result = request("adopt", roots=[tree])
    assert result == dict(adopted=[1, 2, 3, 9], refused=[4, 5, 6, 7, 8], pending=[])


def filesystem():
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        root = Path(directory) / "isolation-fixture"
        root.mkdir(mode=0o700)
        def invoke(op, **params):
            return json.loads(subprocess.check_output([Path(sys.argv[1]).resolve(), "--isolation"],
                input=json.dumps(dict(op=op, **params)) + "\n", text=True, cwd=directory,
                env={"TICO_SYNTHETIC": "1"}, timeout=5))

        checkout = root / "checkout"
        checkout.mkdir(mode=0o700)
        sidecar = checkout / "disabled"
        sidecar.touch(mode=0)
        regular = checkout / "notes"
        regular.touch(mode=0o600)
        binary = checkout / "tool"
        binary.touch(mode=0o700)
        external = Path(directory) / "witness"
        external.touch(mode=0o600)
        os.link(external, checkout / "hard")
        (checkout / "symlink").symlink_to(external)
        os.mkfifo(checkout / "fifo")
        (root / "execution").symlink_to(directory)
        roots = ["checkout", "checkout", "execution", "checkout/."]
        assert invoke("share", roots=["checkout", ".."]) == {"op": "refused"}
        assert regular.stat().st_mode & 0o777 == 0o600
        first = invoke("share", roots=roots)
        assert first["roots"] == ["checkout", "execution", "checkout/."]
        assert first["changed"] == 3 and first["skipped"] == 9
        assert regular.stat().st_mode & 0o777 == 0o660
        assert binary.stat().st_mode & 0o777 == 0o770
        assert external.stat().st_mode & 0o777 == 0o600
        assert sidecar.stat().st_mode & 0o777 == 0
        before = regular.stat().st_ctime_ns
        time.sleep(.02)
        assert invoke("share", roots=roots)["changed"] == 0
        assert regular.stat().st_ctime_ns == before

        sessions = root / "relationship-runs"
        scratch = sessions / "interrupted"
        scratch.mkdir(parents=True)
        (scratch / "result").write_text("synthetic")
        assert invoke("scratch", uid=os.geteuid()+1)["changed"] == 0 and scratch.is_dir()
        assert invoke("scratch", uid=os.geteuid())["changed"] == 2
        assert sessions.is_dir() and not scratch.exists()
        scratch.mkdir()
        (scratch / "other").symlink_to(external)
        assert invoke("scratch", startup=True) == {"op": "refused"} and external.is_file()
        (scratch / "other").unlink()
        assert invoke("scratch", startup=True)["changed"] == 2 and not sessions.exists()


class IdleHub(Endpoint):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/claim"):
            hub = self.server
            hub.claims.append(self.headers.get("Idempotency-Key"))
            if len(hub.claims) == 2:
                # The first empty response starts the timer. Hold this fresh
                # claim beyond that deadline, then force a retry with its key.
                time.sleep(1.15)
                self.send_response(503)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if len(hub.claims) == 3:
                hub.recovered = time.monotonic()
        self.answer({})


def engine_idle():
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as fixture, \
            ThreadingHTTPServer(("127.0.0.1", 0), IdleHub) as hub:
        root = Path(fixture)
        hub.claims = []
        hub.recovered = None
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="test",
                      token="synthetic", projects_dir="projects", synthetic_idle_exit_secs=1)
        (root / "runner.json").write_text(json.dumps(config))
        try:
            out = subprocess.check_output([sys.executable, TESTS.parent / "supervisor.py",
                "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"], timeout=15)
            assert json.loads(out) == dict(finished=0, slept=True)
            assert hub.recovered and time.monotonic() - hub.recovered >= .99
            assert hub.claims[1] and hub.claims[1] == hub.claims[2] != hub.claims[0]
        finally:
            hub.shutdown()


for check in (sandbox, identity, leases, adoption, filesystem, engine_idle, sweep_decisions, sweep_groups):
    if check in (sweep_decisions, sweep_groups):
        record_call(check, request)
    else:
        check()
    print("synthetic isolation policy passed", check.__name__, flush=True)
