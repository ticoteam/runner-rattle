"""Checkout waiting and task placement with generated Git and fake PI."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from restart import Endpoint


PI = """
import json, os, pathlib, sys, time
root = pathlib.Path(os.environ['HOME'])
for line in sys.stdin:
    p = json.loads(line)
    if p.get("type") != "prompt":
        continue
    with (root / "paths").open("a") as f:
        f.write(str(pathlib.Path.cwd().relative_to(root)) + "\\n")
    if not (root / "active").exists():
        (root / "active").touch()
        while not (root / "release").exists():
            time.sleep(.01)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
"""


def attempt(aid, bot, settings=None, **fields):
    return dict(id=aid, bot=bot, config=dict(runtime="pi", **(settings or {})),
                prompt=aid, lease_seconds=90, **fields)


def sequence():
    wait = dict(start_reserved=True, start_reservation_seconds=30)
    person = dict(from_actor="human:fixture")
    first = "01a19806-0460-77a7-860b-b797cea30000"
    return [
        attempt("holding", "owner"),
        attempt("routine", "timer", **wait),
        attempt("person", "reader", message=person, **wait),
        attempt("cancel", "cancel", **wait),
        attempt("named", first, dict(folder="bot-first", name="renamed")),
        attempt("shared", "branch", dict(repo="local/bot-first.git", shared_from="source")),
        attempt("child", "owner", task=dict(id="child", session_task_id="parent")),
        attempt("reuse", "owner", task=dict(id="child"), lane="task:parent"),
        attempt("explicit", "guard"),
        attempt("named-link", "trap", dict(folder="bot-trap")),
        attempt("shared-link", "trap", dict(shared_from="source", repo="local/bot-trap.git")),
        attempt("listed-link", "owner", worktrees=[dict(path="bot-trap")]),
        attempt("session-link", "owner", task=dict(id="blocked")),
        attempt("bad-lane", "owner", lane="task:../invalid"),
        attempt("no-task", "owner", dict(memory_pass=True)),
    ]


class Lanes(Endpoint):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=6, start_places=True))
        if self.path.endswith("/jobs/claim"):
            n = hub.index
            if n >= len(hub.jobs) or (n and not (hub.root / "active").exists()) or (
                    n >= 4 and len(hub.done) < n):
                return self.answer({})
            hub.index += 1
            return self.answer(dict(attempt=hub.jobs[n]))
        aid = self.path.split("/")[-2]
        if self.path.endswith("/start-place"):
            if data.get("waiting"):
                hub.waits.append((aid, data["waiting"]))
                if len(set(key for key, _ in hub.waits)) == 3:
                    hub.queued.set()
                return self.answer(dict(reserved=False, stop=aid == "cancel"))
            return self.answer(dict(reserved=True))
        if self.path.endswith("/started"):
            hub.starts.append(aid)
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[aid] = data["outcome"]
            self.answer({})
            if len(hub.done) == len(hub.jobs):
                hub.finished.set()
            return
        self.answer({})


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, (
            ThreadingHTTPServer(("127.0.0.1", 0), Lanes)) as hub:
        root = hub.root = Path(tmp)
        projects = root / "projects"
        for leaf in ["common", "bot-first"]:
            folder = projects / leaf
            folder.mkdir(parents=True)
            for args in [["init", "-q", "-b", "main"], ["commit", "--allow-empty", "-qm", "seed"]]:
                subprocess.run(["/usr/bin/git", *args], cwd=folder, check=True, timeout=5,
                    env=dict(PATH="/usr/bin:/bin", HOME=tmp, GIT_CONFIG_GLOBAL="/dev/null",
                             GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                             GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="local@example.invalid",
                             GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="local@example.invalid"))
        protected = root / "repository-fixture/protected"
        protected.mkdir(parents=True)
        (protected / "note").write_text("preserve")
        sessions = projects / "sessions/bot-owner"
        sessions.mkdir(parents=True)
        for alias in [projects / "bot-trap", projects / "alias", sessions / "blocked"]:
            alias.symlink_to(protected, target_is_directory=True)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        repos = dict.fromkeys(["owner", "reader", "timer", "cancel"], "projects/common")
        repos["guard"] = "projects/alias/subfolder"
        config = dict(projects_dir="projects", repos=repos, token="synthetic", runner_id="lanes",
                      synthetic_session_checkouts=True, capacity=6, url=f"http://127.0.0.1:{hub.server_port}")
        (root / "runner.json").write_text(json.dumps(config))
        hub.starts, hub.waits, hub.done, hub.index, hub.jobs = [], [], {}, 0, sequence()
        hub.queued, hub.finished = threading.Event(), threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        try:
            assert hub.queued.wait(15), (proc.poll(), hub.index, hub.starts, hub.done, hub.waits)
            assert hub.starts == ["holding"] and all(v == "pre-start requirements" for _, v in hub.waits)
            (root / "release").touch()
            assert hub.finished.wait(30), (proc.poll(), hub.index, hub.starts, hub.done)
            assert hub.starts == ["holding", "person", "routine", "named", "shared", "child", "reuse"]
            assert all((result == "completed") == (aid in hub.starts) for aid, result in hub.done.items())
            assert (root / "paths").read_text().splitlines() == (
                ["projects/common"] * 3 + ["projects/bot-first"] * 2 + ["projects/sessions/bot-owner/parent"] * 2)
            assert (sessions / "parent/.git").is_file() and not (sessions / "child").exists()
            assert (protected / "note").read_text() == "preserve" and len(list(protected.iterdir())) == 1
        finally:
            (root / "release").touch()
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
    print("checkout wait, person priority, stop, task reuse and root refusals passed")
