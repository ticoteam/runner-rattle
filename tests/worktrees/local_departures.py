"""Interleave assignment responses and an SSE outage with local-only cleanup."""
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


def wait_for(path, seconds=10):
    deadline = time.monotonic() + seconds
    while not path.is_file():
        if time.monotonic() > deadline:
            return False
        time.sleep(.01)
    return True


def wrapped():
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    original = supervisor.Processes.action

    def action(self, request):
        result = original(self, request)
        if request["op"] == "git" and request["args"][:3] == ["worktree", "remove", "--"] and \
                request["cwd"] == "projects/repos/away" and "error" not in result:
            key = Path(request["args"][-1]).name
            if key in ("job00", "job01", "job12"):
                (self.root / ("done-" + key)).touch()
                assert wait_for(self.root / ("continue-" + key))
        return result

    supervisor.Processes.action = action
    return supervisor.main()


class Assignments(Endpoint):
    def do_GET(self):
        hub = self.server
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if "after=" in self.path:
                hub.offline.set()
                if not hub.connect.wait(12):
                    return
                self.wfile.write(b'id: 2\nevent: ready\ndata: {"seq":2,"after":2}\n\n'
                                 b'id: 3\nevent: runner\ndata: {"kind":"assignments"}\n\n')
                self.wfile.flush()
                hub.finished.wait(25)
                return
            self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
            self.wfile.flush()
            if not wait_for(hub.root / "done-job00"):
                return
            self.wfile.write(b'id: 2\nevent: runner\ndata: {"kind":"assignments"}\n\n')
            self.wfile.flush()
            (hub.root / "continue-job00").touch()
            if not wait_for(hub.root / "done-job01"):
                return
            self.wfile.write(b'event: expired\ndata: {}\n\n')
            self.wfile.flush()
            (hub.root / "continue-job01").touch()
            return
        if self.path.endswith("/runners/me/session-tasks"):
            hub.asked = True
        if not self.path.endswith("/runners/assignments"):
            return self.answer([])
        hub.reads += 1
        if hub.reads == 3:
            hub.pending.set()
            hub.refuse.wait(10)
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if hub.reads == 4:
            hub.retry.set()
            hub.reassign.wait(10)
        bots = ["here"] if hub.reads < 4 else ["here", "back"]
        self.answer([dict(bot=bot, config=dict(runtime="pi")) for bot in bots])

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          ThreadingHTTPServer(("127.0.0.1", 0), Assignments) as hub):
        root = hub.root = Path(tmp)
        settings = root / "runner.json"
        projects = root / "projects"
        cfg = dict(projects_dir="projects", token="synthetic", runner_id="local", repos={},
                   synthetic_session_checkouts=True, synthetic_events=True, closed_tasks={},
                   synthetic_session_departures=dict(apply=True, local_batches=True, held=[]),
                   url=f"http://127.0.0.1:{hub.server_port}")
        for bot in ("away", "back", "here"):
            leaf = "repos/" + bot
            cfg["repos"][bot] = "projects/" + leaf
            (projects / leaf).mkdir(parents=True)
            git(root, leaf, "init", "-q", "-b", "main")
            (projects / leaf / "tracked").write_text("local")
            git(root, leaf, "add", "tracked")
            git(root, leaf, "commit", "-qm", "seed")
        tasks = [("away", f"job{i:02d}") for i in range(13)]
        tasks.insert(1, ("back", "returning"))
        tasks += [("away", "draft"), ("here", "assigned")]
        names = {}
        for index, (bot, task) in enumerate(tasks):
            rel = f"sessions/bot-{bot}/{task}"
            cfg["closed_tasks"][task] = True
            spec = dict(link_id=f"session-{bot}-{task}", branch=f"rattle-session/{bot}/{task}", path=rel)
            settings.write_text(json.dumps(dict(cfg, bot=bot, task=task, worktrees={bot: spec})))
            subprocess.run([sys.executable, supervisor, "--root", root, "--binary", binary,
                            "worktree", "add", bot], check=True, timeout=12, capture_output=True)
            path = names[task] = projects / rel
            if task == "draft":
                git(root, rel, "commit", "--allow-empty", "-qm", "unpublished")
                (path / "draft").write_text("staged")
                git(root, rel, "add", "draft")
                (path / "draft").write_text("editing")
            admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
            for item in (path, admin / "index", admin / "logs/HEAD"):
                os.utime(item, (1000 + index, 1000 + index))
        settings.write_text(json.dumps(cfg))
        hub.reads, hub.asked = 0, False
        hub.pending, hub.refuse, hub.retry, hub.reassign = [threading.Event() for _ in range(4)]
        hub.offline, hub.connect, hub.finished = [threading.Event() for _ in range(3)]
        report = root / "state-local/departures.json"
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, __file__, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.pending.wait(12), (runner.poll(), hub.reads)
            assert not names["job00"].exists() and all(p.is_dir() for k, p in names.items() if k != "job00")
            hub.refuse.set()
            assert hub.retry.wait(8), (runner.poll(), hub.reads)
            assert names["returning"].is_dir() and names["job01"].is_dir()
            hub.reassign.set()
            assert hub.offline.wait(8), (runner.poll(), hub.reads)
            assert not names["job01"].exists() and names["job02"].is_dir() and names["returning"].is_dir()
            hub.connect.set()
            assert wait_for(root / "done-job12", 20), (runner.poll(), hub.reads)
            assert json.loads(report.read_text()) == [f"away/job{i:02d}" for i in range(2, 12)]
            (root / "continue-job12").touch()
            deadline = time.monotonic() + 8
            while json.loads(report.read_text()) != ["away/job12"]:
                assert time.monotonic() < deadline, (runner.poll(), hub.reads)
                time.sleep(.03)
            assert hub.reads == 5 and not hub.asked
            assert all(path.is_dir() == (not key.startswith("job")) for key, path in names.items())
            assert (names["draft"] / "draft").read_text() == "editing"
            assert git(root, "sessions/bot-away/draft", "show", ":draft") == "staged"
            assert git(root, "sessions/bot-away/draft", "log", "-1", "--format=%s").strip() == "unpublished"
        finally:
            hub.refuse.set()
            hub.reassign.set()
            hub.connect.set()
            hub.finished.set()
            for key in ("job00", "job01", "job12"):
                (root / ("continue-" + key)).touch()
            runner.terminate()
            runner.wait(timeout=12)
            hub.shutdown()
        assert runner.returncode == 0
    print("local departures stop on assignment wake, refusal and outage, then remove ten and one without an extra sync")


if __name__ == "__main__":
    sys.exit(wrapped())
