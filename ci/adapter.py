"""Account for the supervisor separately in the HTTP and idle measurements."""
import json
import os
from pathlib import Path
import resource
import sys
import time
from resources import metrics

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import supervisor

assert __debug__ and os.environ.get("GITHUB_ACTIONS") == "true"
root = Path(sys.argv[sys.argv.index("--root") + 1])
assert root.parent == Path("/tmp") and root.name.startswith("runner-rattle-")
assert root.stat().st_mode & 0o077 == 0
calls = 0
sqlite_us = 0


class Adapter(supervisor.Processes):
    def action(self, request):
        global calls, sqlite_us
        if request["op"] != "sqlite":
            return super().action(request)
        calls += 1
        start = time.monotonic_ns()
        try:
            return super().action(request)
        finally:
            sqlite_us += (time.monotonic_ns() - start) / 1000


supervisor.Processes = Adapter
start = time.monotonic_ns()
code = 1
try:
    code = supervisor.main()
finally:
    duration = (time.monotonic_ns() - start) / 1e9
    record = dict(adapter=metrics(resource.getrusage(resource.RUSAGE_SELF), duration),
                  runner=metrics(resource.getrusage(resource.RUSAGE_CHILDREN), duration),
                  sqlite_calls=calls, sqlite_wall_us=sqlite_us, exit_code=code)
    (root / "actors.json").write_text(json.dumps(record))
raise SystemExit(code)
