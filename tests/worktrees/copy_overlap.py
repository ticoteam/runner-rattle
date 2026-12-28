"""A stalled local ref write cannot own the scheduler or the task's checkout."""
from http.server import ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter

from copy_retry import Fixture, WIP, wrapped
from maintenance import Hub


class Service(Hub):
    def do_GET(self):
        hub = self.server
        if self.path.endswith("/runners/me/worktrees"):
            hub.passes += 1
            return self.answer(dict(worktrees=[
                dict(spec, id=name, owner="bot:pi",
                     task_status="closed" if name == hub.closed else "open")
                for name, spec in hub.links.items()]))
        self.answer([])

    def do_POST(self):
        import json
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        rows = {row["link_id"]: row for row in body.get("worktrees", [])}
        if rows:
            hub.reports.append(rows)
        actions = []
        if hub.closed:
            actions.append(dict(action="remove", link_id=hub.closed))
        self.answer(dict(turns_at_once=1, worktree_actions=actions))


def wait(proc, condition, limit):
    until = time.monotonic() + limit
    while not condition():
        assert proc.poll() is None, proc.returncode
        assert time.monotonic() < until, "stalled backup held up an independent operation"
        time.sleep(.05)


def check(fix, count):
    slow = [f"slow{i}" for i in range(count)]
    names = slow + ["healthy"]
    heads = {}
    for name in names:
        fix.call(name, "add")
        heads[name] = fix.commit(name, name)
    (fix.root / "stall").touch()
    record = fix.root / "stalled"
    if count > 1:
        (fix.root / "short").touch()
    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as hub:
        hub.links = {name: fix.link(name) for name in names}
        hub.passes, hub.reports, hub.closed = 0, [], ""
        fix.config(url=f"http://127.0.0.1:{hub.server_port}", closed_tasks={slow[0]: True},
                   synthetic_worktree_links=hub.links)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        start = time.monotonic()
        proc = subprocess.Popen([sys.executable, __file__, "--root", str(fix.root),
                                 "--binary", fix.binary, "run"], stdout=subprocess.DEVNULL)
        try:
            wait(proc, lambda: record.exists() and record.stat().st_size, 10)
            wait(proc, lambda: any(report.get("healthy", {}).get("backed_up") == heads["healthy"]
                                   for report in hub.reports), 18)
            assert fix.ref(WIP + "healthy") == heads["healthy"]
            if count == 1:
                pid = int(record.read_text().split()[1])
                assert Path(f"/proc/{pid}").exists()
                assert fix.git(fix.tree("slow0"), "status", "--porcelain") == ""
                fix.git(fix.base, "merge", "--ff-only", "--no-edit", heads["slow0"])
                hub.closed = "slow0"
                wait(proc, lambda: any(r.get("slow0", {}).get("state") == "removed"
                                        for r in hub.reports), 20)
                assert not fix.tree("slow0").exists() and hub.passes >= 2
                assert Path(f"/proc/{pid}").exists(), "removal waited on copy"
                assert fix.ref(WIP + "slow0") is None
            else:
                wait(proc, lambda: any(all("in time" in r.get(name, {}).get("backup_error", "")
                                           for name in slow) for r in hub.reports), 20)
                assert all(fix.ref(WIP + name) is None for name in slow)
                assert (fix.root / "lock-released").exists()
                assert not (fix.base / ".git/probe.lock").exists()
            counts = Counter(line.split()[0] for line in record.read_text().splitlines())
            assert counts == Counter(slow), ("stalled copy starts", counts)
            print(f"copy overlap: {count} stalled, healthy verified, {hub.passes} passes, "
                  f"{len(hub.reports)} reports in {time.monotonic() - start:.3f}s")
        finally:
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()


if __name__ == "__main__":
    if "--root" in sys.argv:
        sys.exit(wrapped())
    for size in (1, 9):
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
            check(Fixture(temp, str(Path(sys.argv[1]).resolve())), size)
