"""Process selection with data and handles from disposable fixtures only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def sweep_decisions(request):
    def row(pid, **rest):
        return dict(pid=pid, start=3, **rest)

    table = [row(2, group=2), row(3, parent=2, group=2), row(4, group=2),
             row(5, session=20), row(6, group=20), row(7, group=20, zombie=True),
             row(8, parent=9), row(9, parent=8)]
    result = request("sweep", processes=table, groups=[2, 20], keep=[2], keep_trees=[2],
                     marks=[row(6, ours=False), row(9, ours=True)])
    assert result["targets"] == [4, 5, 9] and not result["report"]
    assert request("sweep", processes=table, groups=[2])["targets"] == []
    assert request("sweep", processes=table, tracked=[dict(pid=8, start=2)])["targets"] == []
    assert request("sweep", processes=table, tracked=[row(8)])["targets"] == [8]
    assert request("sweep", processes=[row(3), row(3)])["op"] == "duplicate_pid"
    sensitive = "fixture-key-long-tail " * 6
    lead = "tool " + "."*59 + " "
    commands = ["bin/mock ping"]*18 + [lead+sensitive, lead+"token="+"abcd"*36,
                                       "worker --token abcdefgh", "worker foo", "worker bar"]
    table = [row(i, in_scope=True, command=cmd) for i, cmd in enumerate(commands, 100)]
    report = request("sweep", processes=table, stopped=table, grants=[sensitive])["report"]
    summary = report["leftover_processes"]
    assert summary["count"] == len(table) and len(summary["top"]) == 5
    assert summary["top"][0] == dict(command="bin/mock ping", count=18)
    assert report["programs"] == "mock, tool, worker"
    assert all(len(item["command"]) <= 80 for item in summary["top"])
    assert "••••" in report["text"] and "abcd" not in str(report) and "fixture-key" not in str(report)


WORKER = r"""
import json, os, pathlib, signal, sys, time
if sys.argv[1] == 'resistant':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
print(json.dumps(dict(pid=os.getpid(), parent=os.getppid(), group=os.getpgid(0), session=os.getsid(0),
    start=int(pathlib.Path('/proc/self/stat').read_text().rsplit(')',1)[-1].split()[19]))), flush=True)
if sys.argv[1] == 'reader':
    os.kill(os.getpid(), signal.SIGSTOP)
time.sleep(30)
"""


def sweep_groups(request):
    # Only these fixture handles can receive signals. A snapshot pid is used
    # to select a handle. It is never passed to an OS signalling function.
    assert __debug__ and os.environ.get("GITHUB_ACTIONS") == "true"
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import supervisor
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        root = Path(directory)
        (root / "fake").mkdir()
        (root / "fake/codex.py").write_text(WORKER)
        host = supervisor.Processes(root)
        roles = ("kept", "other", "owned", "resistant")
        deadline = time.monotonic()+10
        def poll():
            assert time.monotonic() < deadline
            return host.action(dict(op="poll", ms=50))["events"]

        try:
            for role in roles:
                host.action(dict(op="spawn", provider="codex", id=role, args=[role]))
            rows = {}
            while len(rows) < len(roles):
                for event in poll():
                    assert event["op"] == "in"
                    role = event["id"]
                    row = json.loads(event["line"])
                    assert row["parent"] == host.live[role].pid
                    rows[role] = dict(row, command="fake-codex --token synthetic-placeholder")
            assert len({entry["session"] for entry in rows.values()}) == len(rows)
            fields = dict(processes=list(rows.values()), keep=[rows["kept"]["pid"]],
                          groups=[rows[key]["session"] for key in ("kept", "owned")],
                          marks=[dict(rows["resistant"], ours=True)])
            selected = request("sweep", **fields)["targets"]
            wanted = {"owned", "resistant"}
            assert selected == sorted(rows[key]["pid"] for key in wanted)
            for key in roles:
                if rows[key]["pid"] in selected:
                    host.action(dict(op="signal", id=key, signal="TERM"))
            while "owned" in host.live:
                for event in poll():
                    assert event["id"] == "owned" and event["code"] == -15
            assert set(host.live) == {"kept", "other", "resistant"}
            # A second synthetic mark reader is stopped before it can report.
            # Its timeout must preserve earlier marks for escalation.
            host.action(dict(op="spawn", provider="codex", id="reader", args=["reader"]))
            reader = None
            while reader is None:
                for event in poll():
                    assert event["op"] == "in" and event["id"] == "reader"
                    reader = json.loads(event["line"])
            assert reader["parent"] == host.live["reader"].pid
            stat = Path("/proc") / str(reader["pid"]) / "stat"
            while stat.read_text().rsplit(")", 1)[-1].split()[0] != "T":
                assert time.monotonic() < deadline
                time.sleep(.005)
            began = time.monotonic()
            assert not request("sweep", reader_limit_ms=20, reader_elapsed_ms=19)["stop_reader"]
            time.sleep(.021)
            retry = dict(fields, processes=[rows[key] for key in host.live if key != "reader"],
                         reader_limit_ms=20, reader_elapsed_ms=int((time.monotonic()-began)*1000))
            decision = request("sweep", **retry)
            assert decision["targets"] == [rows["resistant"]["pid"]] and decision["stop_reader"]
            host.action(dict(op="signal", id="reader", signal="KILL"))
            while "reader" in host.live:
                for event in poll():
                    assert event["id"] == "reader" and event["code"] == -9
            assert not stat.exists()
            host.action(dict(op="signal", id="resistant", signal="KILL"))
            while "resistant" in host.live:
                for event in poll():
                    assert event["id"] == "resistant" and event["code"] == -9
            assert set(host.live) == {"kept", "other"}
            assert all(p.poll() is None for p in host.live.values())
            report = request("sweep", **fields, stopped=[rows[key] for key in wanted], mark_timeout=True)["report"]
            assert report["leftover_processes"]["top"] == [dict(command="fake-codex --token ••••", count=2)]
            assert "timed out" in report["text"]
        finally:
            for child in host.live.values():
                supervisor.stop(child)
            host.writer.close()
