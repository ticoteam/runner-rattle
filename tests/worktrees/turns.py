"""Run a real fake-provider turn while four generated task links close."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from restart import Endpoint, PI


TASKS = ("own", "parent", "lane", "other")


class Links(Endpoint):
    def do_GET(self):
        hub = self.server
        if self.path.endswith("/runners/me/worktrees"):
            return self.answer(dict(worktrees=[
                dict(spec, id=key, owner="bot:pi", task_status="closed")
                for key, spec in hub.links.items()
            ]))
        self.answer([])

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            seen = {r["link_id"]: r["state"] for r in body.get("worktrees", [])}
            if seen.get("other") == "removed":
                hub.reports.append(seen)
                hub.unrelated.set()
                if all(seen.get(task) == "removed" for task in TASKS):
                    hub.all_removed.set()
            actions = []
            if (hub.root / "starts").is_file() and not hub.sent:
                actions = [dict(link_id=task, action="remove") for task in TASKS]
                hub.sent = True
            return self.answer(dict(turns_at_once=1, worktree_actions=actions))
        if self.path.endswith("/jobs/claim") and not hub.claimed:
            hub.claimed = True
            return self.answer(dict(attempt=dict(id="active", bot="pi", lane="task:lane",
                task=dict(id="own", session_task_id="parent"), prompt="synthetic",
                config=dict(runtime="pi"), lease_seconds=90)))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.outcome = body["outcome"]
        self.answer({})


def exercise(root, binary, supervisor):
    links = {task: dict(task_id=task, link_id=task, path=f"tasks/{task}/project",
                        branch=f"task/{task}/local", repo="pi", bot="pi") for task in TASKS}
    command = [sys.executable, supervisor, "--root", root, "--binary", binary]
    config = dict(projects_dir="projects", runner_id="turns", token="synthetic",
                  repos=dict(pi="projects/repos/local"), closed_tasks=dict.fromkeys(TASKS, True))
    settings = root / "runner.json"
    paths = {}
    for task, spec in links.items():
        settings.write_text(json.dumps(dict(config, bot="pi", task=task, worktrees=dict(pi=spec))))
        add = subprocess.run(command + ["worktree", "add", "pi"], capture_output=True, timeout=15)
        assert add.returncode == 0, task
        paths[task] = root / "projects" / spec["path"]
        assert paths[task].is_dir()
    (root / "fake").mkdir(exist_ok=True)
    (root / "fake/pi.py").write_text(PI)
    with ThreadingHTTPServer(("127.0.0.1", 0), Links) as hub:
        hub.links, hub.root = links, root
        hub.sent, hub.claimed, hub.outcome = False, False, None
        hub.reports, hub.unrelated, hub.all_removed = [], threading.Event(), threading.Event()
        settings.write_text(json.dumps(dict(config, url=f"http://127.0.0.1:{hub.server_port}",
                                           synthetic_worktree_links=links)))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen(command + ["run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.unrelated.wait(24), (proc.poll(), hub.claimed, hub.sent, hub.outcome)
            assert hub.outcome is None and not paths["other"].exists()
            assert all(paths[task].is_dir() for task in TASKS[:-1]), hub.reports
            (root / "append").touch()
            assert hub.all_removed.wait(15), (proc.poll(), hub.reports, hub.outcome)
            assert hub.outcome == "completed" and not any(path.exists() for path in paths.values())
        finally:
            (root / "append").touch()
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
    print("active task, session and lane protected, unrelated checkout removed")
