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
import sys, time
if sys.argv[1] == 'blocked':
    time.sleep(60)
else:
    sys.stderr.buffer.write(b'z' * 200000 + b'final')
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
                    assert e["code"] == 0 and len(e["stderr"]) == 131072
                    assert e["stderr"].endswith("final")
        assert incoming == list(range(12))
        host.action(dict(op="signal", id="blocked", signal="KILL"))
        while host.live:
            assert time.monotonic() < end
            for e in host.action(dict(op="poll", ms=50))["events"]:
                assert e["id"] == "blocked" and e["code"] == -9
    finally:
        for child in host.live.values():
            supervisor.stop(child)
print("Backpressured stdin, ordered EOF, bounded stderr and group kill passed")
