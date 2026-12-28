"""Measure generated linked checkout removal and independently recover three draft versions."""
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


def free(root):
    stat = os.statvfs(root)
    return stat.f_bavail * stat.f_frsize


def wrapped():
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    original = supervisor.Processes.action

    def action(self, request):
        if request["op"] != "git" or request["args"][:3] != ["worktree", "remove", "--"]:
            return original(self, request)
        before = free(self.root)
        result = original(self, request)
        after = free(self.root)
        with (self.root / "observed").open("a") as log:
            log.write(json.dumps(dict(before=before, after=after, delta=after - before)) + "\n")
        return result

    supervisor.Processes.action = action
    return supervisor.main()


class Low(Endpoint):
    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            self.server.reads += 1
        if self.path.endswith("/runners/me/session-tasks"):
            self.server.asked = True
        self.answer([])

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/runners/heartbeat"):
            self.server.started.set()
            return self.answer(dict(turns_at_once=1))
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          ThreadingHTTPServer(("127.0.0.1", 0), Low) as hub):
        root = Path(tmp)
        settings = root / "runner.json"
        projects = root / "projects"
        base = projects / "bot-away"
        base.mkdir(parents=True)
        git(root, base.name, "init", "-q", "-b", "main")
        (base / "data.bin").write_bytes(bytes(range(256)) * 2048)
        git(root, base.name, "add", "--", "data.bin")
        git(root, base.name, "commit", "-qm", "seed")
        cfg = dict(runner_id="pressure", token="synthetic", projects_dir="projects",
                   repos=dict(away="projects/bot-away"), synthetic_session_checkouts=True, closed_tasks={},
                   url=f"http://127.0.0.1:{hub.server_port}")
        folders, heads, estimates = {}, {}, {}
        committed = bytes(range(256)) + b"\0commit\xff"
        staged = bytes(reversed(range(256))) + b"\0index\xff"
        working = b"\xff\x00edit" + bytes(range(255))
        keys = ("draft", "unpublished", "held", "protected", "first", "second", "spare")
        for i, task in enumerate(keys):
            rel = f"sessions/bot-away/{task}"
            cfg["closed_tasks"][task] = True
            spec = dict(link_id=f"session-away-{task}", branch=f"rattle-session/away/{task}", path=rel)
            settings.write_text(json.dumps(dict(cfg, bot="away", task=task, worktrees=dict(away=spec))))
            subprocess.run([sys.executable, supervisor, "--root", root, "--binary", binary,
                            "worktree", "add", "away"], timeout=10, capture_output=True, check=True)
            path = folders[task] = projects / rel
            if task == "draft":
                file = path / "draft.bin"
                file.write_bytes(committed)
                git(root, rel, "add", "--", file.name)
                git(root, rel, "commit", "-qm", "prior version")
                file.write_bytes(staged)
                git(root, rel, "add", "--", file.name)
                file.write_bytes(working)
            elif task == "unpublished":
                git(root, rel, "commit", "--allow-empty", "-qm", "independent unpublished tip")
            elif task == "protected":
                (path / ".rattle-preserve").write_text("retain")
            heads[task] = git(root, rel, "rev-parse", "HEAD")
            estimates[task] = (path / "data.bin").stat().st_blocks * 512
            admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
            for item in (path, admin / "index", admin / "logs/HEAD"):
                os.utime(item, (1000 + i, 1000 + i))
        target = estimates["first"] + estimates["second"]
        assert target > estimates["first"] > 0
        cfg["synthetic_session_departures"] = dict(apply=True, local_batches=True,
            held=["projects/sessions/bot-away/held"], low_space=dict(target_payload_bytes=target))
        settings.write_text(json.dumps(cfg))
        hub.reads, hub.asked = 0, False
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        report = root / "state-pressure/session-space.json"
        batches = root / "state-pressure/departures.json"
        for turn in range(2):
            hub.started = threading.Event()
            runner = subprocess.Popen([sys.executable, __file__, "--root", root, "--binary", binary, "run"],
                                      stdout=subprocess.DEVNULL)
            try:
                assert hub.started.wait(10)
                if turn == 0:
                    deadline = time.monotonic() + 10
                    while not batches.exists():
                        assert runner.poll() is None and time.monotonic() < deadline
                        time.sleep(.03)
                else:
                    time.sleep(.5)
                assert json.loads(batches.read_text()) == ["away/first", "away/second"]
                assert json.loads(report.read_text()) == dict(phase="target", removed=2,
                    target_payload_bytes=target, estimated_released_payload_bytes=target)
            finally:
                runner.terminate()
                assert runner.wait(timeout=12) == 0
        hub.shutdown()
        assert hub.reads == 2 and not hub.asked
        for task, path in folders.items():
            assert path.is_dir() == (task not in ("first", "second")), task
            assert git(root, base.name, "rev-parse", "refs/heads/rattle-session/away/" + task) == heads[task]
        observed = [json.loads(line) for line in (root / "observed").read_text().splitlines()]
        assert len(observed) == 2
        delta = sum(row["after"] - row["before"] for row in observed)
        assert delta == sum(row["delta"] for row in observed)
        print(f"linked sessions estimated tracked payload bytes {target}, observed statvfs free byte delta {delta}")
        draft = folders["draft"]

        def recover(ref):
            return subprocess.check_output(["/usr/bin/git", "show", ref], cwd=draft, timeout=5,
                stderr=subprocess.DEVNULL, env=dict(PATH="/usr/bin:/bin", HOME=str(root),
                    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file"))

        assert recover("HEAD:draft.bin") == committed
        assert recover(":draft.bin") == staged
        assert (draft / "draft.bin").read_bytes() == working
    print("generated low-space stop and restart, preserved unpublished tip, binary commit, index and draft")


if __name__ == "__main__":
    sys.exit(wrapped())
