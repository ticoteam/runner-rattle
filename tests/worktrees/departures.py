"""Remove only cold, closed and idle sessions in generated local repositories."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import Endpoint


class Assignment(Endpoint):
    def do_GET(self):
        hub = self.server
        if self.path.endswith("/runners/me/session-tasks"):
            hub.asked = True
        if not self.path.endswith("/runners/assignments"):
            return self.answer([])
        hub.answers += 1
        if hub.mode == "malformed":
            return self.answer([{}])
        if hub.mode == "live" and hub.answers == 1:
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        bots = ["here"]
        if hub.report.is_file():
            if hub.first is None:
                hub.first = json.loads(hub.report.read_text())
            bots.append("back")
        elif not all(path.is_dir() for path in hub.paths):
            hub.too_early = True
        return self.answer([dict(bot=bot, config=dict(runtime="pi")) for bot in bots])

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/runners/heartbeat"):
            self.server.seen.set()
            return self.answer(dict(turns_at_once=1))
        self.answer({})


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        root = Path(tmp)
        settings = root / "runner.json"
        projects = root / "projects"
        command = [sys.executable, supervisor, "--root", root, "--binary", binary]
        cfg = dict(projects_dir="projects", token="synthetic", runner_id="prepare", repos={},
                   synthetic_session_checkouts=True, closed_tasks={})
        for bot in ("away", "here", "back"):
            leaf = f"repos/{bot}"
            cfg["repos"][bot] = f"projects/{leaf}"
            (projects / leaf).mkdir(parents=True)
            git(root, leaf, "init", "-q", "-b", "main")
            (projects / leaf / "tracked").write_text("synthetic")
            git(root, leaf, "add", "--", "tracked")
            git(root, leaf, "commit", "-qm", "seed")
        cfg["repos"]["alias"] = cfg["repos"]["here"]
        now = int(time.time())
        rows = [("away", f"job{i:02d}") for i in range(11)] + [
            ("back", "reassigned"), ("here", "assigned"), ("alias", "shared"),
            ("away", "held"), ("away", "dirty"), ("away", "new"), ("away", "open"),
            ("away", "unpublished"), ("away", "recentlog")]
        paths = {}
        for bot, task in rows:
            cfg["closed_tasks"][task] = task != "open"
            rel = f"sessions/bot-{bot}/{task}"
            spec = dict(link_id=f"session-{bot}-{task}", branch=f"rattle-session/{bot}/{task}", path=rel)
            settings.write_text(json.dumps(dict(cfg, bot=bot, task=task, worktrees={bot: spec})))
            result = subprocess.run(command + ["worktree", "add", bot], timeout=12, capture_output=True)
            assert result.returncode == 0, (bot, task)
            path = projects / rel
            paths[task] = path
            if task == "dirty":
                (path / "draft").write_text("unfinished")
            if task == "unpublished":
                git(root, rel, "commit", "--allow-empty", "-qm", "local only")
            admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
            seconds = 300 if task == "new" else 2 * 86400
            if task.startswith("job"):
                seconds += 100 - int(task[3:]) * 5
            if task == "reassigned":
                seconds += 52
            for item in (path, admin / "index", admin / "logs/HEAD"):
                if task == "recentlog" and item.name == "HEAD":
                    continue
                os.utime(item, (now - seconds, now - seconds))

        for mode in ("blind", "malformed", "live"):
            with ThreadingHTTPServer(("127.0.0.1", 0), Assignment) as hub:
                report = root / f"state-{mode}/departures.json"
                hub.mode, hub.report, hub.paths = mode, report, list(paths.values())
                hub.asked, hub.too_early, hub.answers, hub.first = False, False, 0, None
                hub.seen = threading.Event()
                held = None if mode == "blind" else ["projects/sessions/bot-away/held"]
                settings.write_text(json.dumps(dict(cfg, runner_id=mode,
                    synthetic_session_departures=dict(apply=True, held=held),
                    url=f"http://127.0.0.1:{hub.server_port}")))
                threading.Thread(target=hub.serve_forever, daemon=True).start()
                runner = subprocess.Popen(command + ["run"], stdout=subprocess.DEVNULL)
                try:
                    assert hub.seen.wait(12), (mode, runner.poll(), hub.answers)
                    if mode == "live":
                        deadline = time.monotonic() + 24
                        while not report.exists() or json.loads(report.read_text()) != ["away/job10"]:
                            assert runner.poll() is None and time.monotonic() < deadline, (
                                hub.answers, hub.first, json.loads(report.read_text()) if report.exists() else [])
                            time.sleep(.03)
                        assert hub.first == [f"away/job{i:02d}" for i in range(10)]
                        assert hub.answers >= 3
                    else:
                        time.sleep(.2)
                        assert not report.exists() and all(p.is_dir() for p in paths.values())
                    assert not hub.too_early and not hub.asked
                finally:
                    runner.terminate()
                    assert runner.wait(timeout=12) == 0
                    hub.shutdown()
        for task, path in paths.items():
            assert path.is_dir() == (not task.startswith("job")), task
        assert (paths["dirty"] / "draft").read_text() == "unfinished"
        assert git(root, "sessions/bot-away/unpublished", "log", "-1", "--format=%s").strip() == "local only"
        print("departed bot sweep, fresh assignments, idle batches, repository sharing and local work passed")
