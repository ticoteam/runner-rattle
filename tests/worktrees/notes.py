"""Synthetic run-scoped note commits and preservation of the rest of the index."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint


JOBS = ("task", "stateless", "link", "attributes", "failed", "owner", "main")
CLAUDE = r'''
import json, os, pathlib, subprocess, sys
root = pathlib.Path(os.environ["HOME"])
here = pathlib.Path.cwd()
assert root.parent == pathlib.Path("/tmp") and root.name.startswith("runner-rattle-")
key = "main" if here == root / "projects/bot-notes" else here.name
assert key == "main" or here.parent == root / "projects/sessions/bot-notes"
assert json.loads(sys.stdin.readline())["type"] == "user"
if key == "stateless":
    env = dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="local@example.invalid",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="local@example.invalid")
    (here / "code.txt").write_text("task output")
    for args in (["add", "--", "code.txt"], ["commit", "-qm", "task output"]):
        subprocess.run(["/usr/bin/git", *args], check=True, cwd=here, env=env, capture_output=True, timeout=5)
for name in ("memory/note.md", "knowledge/lesson.md"):
    leaf = here / name
    leaf.parent.mkdir()
    leaf.write_text(key)
(here / "scratch").write_text("loose")
if key == "link":
    (here / "memory/linked").symlink_to(root / "other")
if key == "attributes":
    (here / ".gitattributes").write_text("memory/* text\n")
print(json.dumps(dict(type="system", subtype="init", session_id="fixture-" + key)), flush=True)
print(json.dumps(dict(type="result", result="synthetic", is_error=key == "failed")), flush=True)
sys.stdin.read()
'''


class Notes(Endpoint):
    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.index == len(JOBS) or hub.index != len(hub.done):
                return self.answer({})
            key = JOBS[hub.index]
            hub.index += 1
            if key == "owner":
                hub.marker.write_text(json.dumps(dict(hub.owner, bot="other")))
            if key == "main":
                hub.marker.write_text(json.dumps(hub.owner))
                git(hub.root, "bot-notes", "rm", "-q", "--", "AGENT.md")
                code = hub.root / "projects/bot-notes/code.txt"
                code.write_text("staged")
                git(hub.root, "bot-notes", "add", "--", "code.txt")
                code.write_text("working")
            attempt = dict(id=key, bot="notes", lane="main", prompt="synthetic", lease_seconds=90,
                           config=dict(runtime="claude", stateless=key == "stateless"))
            if key != "main":
                attempt.update(lane=f"task:{key}", task=dict(id=key))
            return self.answer(dict(attempt=attempt))
        key = self.path.split("/")[-2]
        if self.path.endswith("/events"):
            for row in body["events"]:
                if row["kind"] == "diagnostic" and "Local notes could not" in row["payload"].get("text", ""):
                    hub.refused.append(key)
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            folder = "bot-notes" if key == "main" else f"sessions/bot-notes/{key}"
            hub.heads[key] = git(hub.root, folder, "rev-parse", "HEAD")
            hub.done[key] = body["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Notes) as hub):
        root = hub.root = Path(tmp)
        base = root / "projects/bot-notes"
        base.mkdir(parents=True)
        for leaf in ("AGENT.md", "code.txt"):
            (base / leaf).write_text("seed")
        git(root, base.name, "init", "-q", "-b", "main")
        git(root, base.name, "add", "--", "AGENT.md", "code.txt")
        git(root, base.name, "commit", "-qm", "seed")
        seed = git(root, base.name, "rev-parse", "HEAD")
        admin = (base / ".git").stat()
        hub.owner = dict(runner="record", bot="notes", admin=f"{admin.st_dev}-{admin.st_ino}")
        hub.marker = base / ".git/rattle-notes"
        hub.marker.write_text(json.dumps(hub.owner))
        (root / "other").write_text("unchanged")
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        cfg = dict(projects_dir="projects", runner_id="record", token="synthetic",
                   repos=dict(notes="projects/bot-notes"), url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_note_commits=True, synthetic_session_checkouts=True)
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.index, hub.done, hub.refused, hub.heads, hub.finished = 0, {}, [], {}, threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(35), (runner.poll(), hub.index, hub.done)
            assert hub.refused == ["link", "attributes", "owner"], hub.refused
            for key in JOBS:
                assert hub.done[key] == ("failed" if key == "failed" else "completed"), hub.done
                folder = "bot-notes" if key == "main" else f"sessions/bot-notes/{key}"
                tree = root / "projects" / folder
                assert (tree / "scratch").read_text() == "loose"
                assert (tree / "memory/note.md").read_text() == key
                if key in ("main", "task"):
                    assert hub.heads[key] != seed and git(root, folder, "rev-parse", "HEAD^") == seed
                    assert git(root, folder, "log", "-1", "--format=%B").strip() == (
                        f"Memory from run {key}\n\nTico-Run: {key}")
                    assert git(root, folder, "show", "--name-only", "--format=", "HEAD").splitlines() == [
                        "knowledge/lesson.md", "memory/note.md"]
                else:
                    if key == "stateless":
                        assert git(root, folder, "log", "-1", "--format=%s").strip() == "task output"
                    else:
                        assert hub.heads[key] == seed
                    assert "?? memory/" in git(root, folder, "status", "--porcelain")
            assert (base / "code.txt").read_text() == "working"
            assert git(root, base.name, "show", ":code.txt") == "staged"
            assert git(root, base.name, "show", "HEAD:code.txt") == "seed"
            assert git(root, base.name, "show", "HEAD:AGENT.md") == "seed"
            assert git(root, base.name, "diff", "--cached", "--name-only").splitlines() == [
                "AGENT.md", "code.txt"]
            assert (root / "other").read_text() == "unchanged" and not git(root, base.name, "remote")
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("run-stamped task and main notes, stateless, staged deletion, split versions and refusals passed")
