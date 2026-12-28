"""Shared base, distinct task sessions, private copy of committed work."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import Endpoint


PI = """
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
cwd = pathlib.Path.cwd()
for line in sys.stdin:
    p = json.loads(line)
    if p.get("type") != "prompt":
        continue
    path = str(cwd.relative_to(root))
    previous = (cwd/"draft").read_text() if (cwd/"draft").exists() else ""
    info = dict(path=path, previous=previous, base=(cwd/"seed").read_text(),
                private=(cwd/"loose").exists(), injected="fixture-private-denied" in p["message"])
    with (root/"visits").open("a") as f:
        f.write(json.dumps(info) + "\\n")
    (cwd/"draft").write_text(path)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
"""


class Branches(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.index == len(hub.jobs) or hub.index != len(hub.done):
                return self.answer({})
            key, bot = hub.jobs[hub.index]
            hub.index += 1
            task = dict(id="common")
            cfg = dict(runtime="pi")
            if bot != "original":
                cfg.update(shared_from="bot:original", repo="local/unused-name.git")
            attempt = dict(id=key, bot=bot, task=task, config=cfg, prompt=key, lease_seconds=90)
            if key == "private":
                attempt.update(personal=True, conversation=dict(id="room"),
                               _repo_rules="fixture-private-denied",
                               worktrees=[dict(repo="demo/work", path="refs/private")])
            return self.answer(dict(attempt=attempt))
        aid = self.path.split("/")[-2]
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/started"):
            hub.starts.append(aid)
        if self.path.endswith("/complete"):
            hub.done[aid] = body["outcome"]
            if len(hub.done) == len(hub.jobs):
                hub.finished.set()
        self.answer({})


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp, (
            ThreadingHTTPServer(("127.0.0.1", 0), Branches) as hub):
        root = Path(temp)
        base = root / "projects/source"
        base.mkdir(parents=True)
        git(root, "source", "init", "-q", "-b", "main")
        (base / "seed").write_text("committed")
        git(root, "source", "add", "seed")
        git(root, "source", "commit", "-qm", "source")
        (base / "seed").write_text("local change")
        (base / "loose").write_text("untracked")
        rules = root / "projects/refs/private/AGENTS.md"
        rules.parent.mkdir(parents=True)
        rules.write_text("fixture-private-denied")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="branches",
                   token="synthetic", projects_dir="projects", synthetic_session_checkouts=True,
                   repos=dict(original="projects/source", conflicting="projects/elsewhere"))
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.jobs = [("source", "original"), ("first", "red"), ("second", "blue"),
                    ("again", "red"), ("private", "red"), ("refused", "conflicting")]
        hub.done, hub.starts, hub.index = {}, [], 0
        hub.finished = threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(25), (runner.poll(), hub.index, hub.starts, hub.done)
            assert hub.starts == ["source", "first", "second", "again", "private"]
            assert all((result == "completed") == (key in hub.starts) for key, result in hub.done.items())
            paths = [f"projects/sessions/bot-{bot}/common" for bot in ("original", "red", "blue")]
            private = ".rattle-personal/branches/red/room"
            visits = [json.loads(line) for line in (root / "visits").read_text().splitlines()]
            assert [visit["path"] for visit in visits] == [*paths, paths[1], private]
            assert all(r["base"] == "committed" and not r["private"] and not r["injected"] for r in visits)
            assert [visit["previous"] for visit in visits] == ["", "", "", paths[1], ""]
            for bot, path in zip(("original", "red", "blue"), paths):
                assert (root / path / "draft").read_text() == path
                assert git(root, path.removeprefix("projects/"), "branch", "--show-current").strip() == (
                    f"rattle-session/{bot}/common")
            assert (base / "seed").read_text() == "local change" and (base / "loose").read_text() == "untracked"
            assert not (base / "draft").exists()
            deadline = time.monotonic() + 4
            while (root / private).exists():
                assert time.monotonic() < deadline
                time.sleep(.03)
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("branch bot session separation and private copy of a shared checkout passed")
