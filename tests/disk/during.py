"""Schedule a late edit and lock inside generated Git fixtures."""
from pathlib import Path
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import supervisor

real_action = supervisor.Processes.action
changed = {"disk-fixture/workspace/bot-late.data/repo": 0,
           "disk-fixture/workspace/bot-editing.data/repo": 0}


def during(self, request):
    answer = real_action(self, request)
    path = request.get("cwd")
    if (path in changed and request["op"] == "git" and request["args"][0] == "rev-list"
            and answer.get("text", "").strip() == "0"):
        changed[path] += 1
        if changed[path] == 2:
            # After both passes have checked history, before the second
            # pass sees the contents. Keep sizes and mtimes unchanged.
            repo = self.root / path
            if "bot-late" in path:
                (repo / ".git" / "index.lock").touch()
            else:
                tracked = repo / "tracked"
                before = tracked.stat()
                tracked.write_text("!!")
                os.utime(tracked, ns=(before.st_atime_ns, before.st_mtime_ns))
    return answer


supervisor.Processes.action = during
sys.exit(supervisor.main())
