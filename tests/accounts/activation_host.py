"""Observe actual primary-process termination before a fallback can start."""
from pathlib import Path
import sys

source = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(source))
import supervisor

assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
real_action = supervisor.Processes.action


def observe(self, request):
    answer = real_action(self, request)
    if request["op"] == "spawn" and request["provider"] == "codex":
        self.primary = request["id"]
    if request["op"] == "poll":
        for item in answer["events"]:
            if item["op"] == "exit" and item["id"] == getattr(self, "primary", None):
                result = "signal" if item["code"] < 0 else "ok" if not item["code"] else "error"
                (self.root / "primary-exit").write_text(result)
    return answer


supervisor.Processes.action = observe
sys.exit(supervisor.main())
