"""Hold a generated local fetch response across a second loopback push."""
from pathlib import Path
import sys
import time

source = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(source))
import supervisor

assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
action = supervisor.Processes.action


def during(self, req):
    answer = action(self, req)
    if (req["op"] == "git" and req["cwd"] == "projects/bot-demo"
            and req["args"][0] == "fetch" and "error" not in answer):
        with (self.root / "fetched").open("a") as trace:
            trace.write("fetch\n")
        if (self.root / "arm").exists() and not (self.root / "paused").exists():
            (self.root / "paused").touch()
            end = time.monotonic() + 12
            while not (self.root / "release").exists():
                assert time.monotonic() < end
                time.sleep(.01)
    return answer


supervisor.Processes.action = during
sys.exit(supervisor.main())
