"""Exercise the process boundary on private fake children only."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import supervisor

assert __debug__ and os.environ["GITHUB_ACTIONS"] == "true"

def failed_output(binary):
    # A failed diagnostic must preserve the exit code of the original error.
    command = [binary, "--config"]
    usage = subprocess.run(command, capture_output=True, timeout=5)
    assert usage.returncode == 2 and usage.stderr.startswith(b"usage: ") and usage.stderr.endswith(b"\n")
    read, write = os.pipe()
    os.close(read)
    with os.fdopen(write, "wb") as closed, open("/dev/full", "wb") as full:
        for sink in (closed, full):
            assert subprocess.run(command, stderr=sink, timeout=5).returncode == 2
            result = subprocess.run([binary, "--wire"], input=b"{}\n", stderr=subprocess.PIPE,
                                    stdout=sink, timeout=5)
            assert result.returncode == 0 and not result.stderr
    print("Preserved usage exit code on EPIPE and ENOSPC. Broken line output stopped cleanly")


failed_output(Path(sys.argv[1]).resolve())
assert list(supervisor.records([b"a\r", b"\nb\n\nc\r\r\n", b"\xc3", b"\xa9"])) == ["a","b","","c\r","é"]
assert list(supervisor.records([b"a"*50000, b"a"*50000, b"\n"], 100000)) == ["a"*100000]
for bad in ([b"x"*100000, b"y\n"], [b"\xff\n"], [b"y"*100001]):
    stream = supervisor.records([b"ok\n", *bad, b"extra\n"], 100000)
    assert next(stream) == "ok"
    try:
        next(stream)
        raise AssertionError("invalid fixture record accepted")
    except ValueError:
        assert not list(stream)
with tempfile.TemporaryDirectory(prefix="runner-rattle-pipes-", dir="/tmp") as tmp:
    root = Path(tmp)
    fake = root / "fake"
    fake.mkdir()
    (fake / "pi.py").write_text("""
import os, pathlib, subprocess, sys, time
if sys.argv[1] == 'blocked':
    time.sleep(60)
elif sys.argv[1] == 'orphan':
    child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"],
                             start_new_session=True)
    pathlib.Path("child-id").write_text(str(child.pid))
    sys.stderr.write('last error')
    sys.stdout.write('last line')
    sys.exit(6)
else:
    sys.stderr.buffer.write(b'z' * 200000 + b'\\nfinal')
    for line in sys.stdin:
        print(line.strip(), flush=True)
""")
    (fake / "codex.py").write_text("""
import os, pathlib, signal, subprocess, sys
marker = pathlib.Path("codex-leftover")
if marker.exists():
    assert not (pathlib.Path("/proc") / marker.read_text()).exists()
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"],
                         start_new_session=True)
marker.write_text(str(child.pid))
if sys.argv[1] == "crash":
    os.kill(os.getpid(), signal.SIGKILL)
""")
    host = supervisor.Processes(root)
    try:
        for key in ("blocked", "ready"):
            host.action(dict(op="spawn", id=key, provider="pi", args=[key]))
        host.action(dict(op="out", id="blocked", frame="a"*500000))
        for n in range(12):
            host.action(dict(op="out", id="ready", frame=n))
        host.action(dict(op="close", id="ready"))
        incoming = []
        end = time.monotonic() + 10
        while "ready" in host.live:
            assert time.monotonic() < end
            for e in host.action(dict(op="poll", ms=50))["events"]:
                assert e["id"] == "ready"
                if e["op"] == "in":
                    incoming.append(int(e["line"]))
                else:
                    assert e["code"] == 0 and e["stderr"] == "final"
        assert incoming == list(range(12))
        host.action(dict(op="signal", id="blocked", signal="KILL"))
        while host.live:
            assert time.monotonic() < end
            for e in host.action(dict(op="poll", ms=50))["events"]:
                assert e["id"] == "blocked" and e["code"] == -9
        host.action(dict(op="spawn", id="orphan", provider="pi", args=["orphan"]))
        rows = []
        while host.live:
            assert time.monotonic() < end
            rows.extend(host.action(dict(op="poll", ms=50))["events"])
        assert [row["op"] for row in rows] == ["in", "exit"]
        assert rows[0]["line"] == "last line"
        assert rows[1]["code"] == 6 and rows[1]["stderr"] == "last error"
        assert not (Path("/proc") / (root/"child-id").read_text()).exists()
        # The exit event allows replacement under the same logical handle.
        # Its first instruction checks that the old descendant is gone.
        for reason, expected in (("crash", -9), ("ordinary", 0)):
            host.action(dict(op="spawn", id="server", provider="codex", args=[reason]))
            events = []
            while host.live:
                assert time.monotonic() < end
                events.extend(host.action(dict(op="poll", ms=50))["events"])
            assert len(events) == 1 and events[0]["op"] == "exit" and events[0]["code"] == expected
            assert not (Path("/proc") / (root/"codex-leftover").read_text()).exists()
        # A stop may race Python initialization and the provider fork.
        host.action(dict(op="spawn", id="early", provider="pi", args=["blocked"]))
        host.action(dict(op="signal", id="early", signal="KILL"))
        while host.live:
            assert time.monotonic() < end
            for event in host.action(dict(op="poll", ms=50))["events"]:
                assert event["id"] == "early" and event["op"] == "exit" and event["code"] == -9
        # Keep real pipe and process ownership through two interrupted waits.
        host.action(dict(op="spawn", id="retry", provider="pi", args=["ready"]))
        host.action(dict(op="close", id="retry"))
        child = host.pipes["retry"]
        poll = child.proc.poll
        calls = []
        def interrupted():
            calls.append(time.monotonic())
            if len(calls) <= 2:
                raise OSError("synthetic wait failure")
            return poll()
        child.proc.poll = interrupted
        events = []
        end = time.monotonic() + 5
        try:
            while host.live:
                assert time.monotonic() < end
                batch = host.action(dict(op="poll", ms=50))["events"]
                for event in batch:
                    if event["op"] == "reap_failed":
                        assert host.live["retry"] is child.proc and child.pidfd < 0
                events.extend(batch)
        finally:
            child.proc.poll = poll
        assert [e["op"] for e in events] == ["reap_failed", "exit"], events
        assert events[-1]["code"] == 0 and "retry" not in host.pipes
        assert calls[1] - calls[0] >= .25 and calls[2] - calls[1] >= .25
    finally:
        for child in host.live.values():
            supervisor.stop(child)
        host.close()
print("Backpressured stdin, ordered EOF, bounded stderr and group kill passed")
