"""Check policy values only. No user switches, browser launches or OS changes."""
import json
import subprocess
import sys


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


for check in (sandbox, identity, leases, adoption):
    check()
    print("synthetic isolation policy passed", check.__name__, flush=True)
