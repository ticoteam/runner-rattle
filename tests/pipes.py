"""Exercise the process boundary on private fake children only."""
from pathlib import Path
import os
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import supervisor

assert __debug__ and os.environ["GITHUB_ACTIONS"] == "true"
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
        # A stop may race Python initialization and the provider fork.
        host.action(dict(op="spawn", id="early", provider="pi", args=["blocked"]))
        host.action(dict(op="signal", id="early", signal="KILL"))
        while host.live:
            assert time.monotonic() < end
            for event in host.action(dict(op="poll", ms=50))["events"]:
                assert event["id"] == "early" and event["op"] == "exit" and event["code"] == -9
    finally:
        for child in host.live.values():
            supervisor.stop(child)
print("Backpressured stdin, ordered EOF, bounded stderr and group kill passed")
