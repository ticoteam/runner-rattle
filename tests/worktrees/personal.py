"""Managed personal turns with real generated Git and no remote access."""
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


BLOCKED = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "SSH_AUTH_SOCK",
           "GIT_ASKPASS", "TICO_CRED_SOCKET", "GIT_CONFIG_COUNT", "GIT_CONFIG_VALUE_0")

CLAUDE = r'''
import json, os, pathlib, subprocess, sys
root = pathlib.Path(os.environ["HOME"])
here = pathlib.Path.cwd()
assert root.parent == pathlib.Path("/tmp") and root.name.startswith("runner-rattle-")
assert here.parent == root / ".rattle-personal/rooms/assistant"
assert json.loads(sys.stdin.readline())["type"] == "user"
assert not set(BLOCKED).intersection(os.environ)
assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
assert os.environ["GIT_CONFIG_GLOBAL"] == "/dev/null"
assert os.environ["GIT_ALLOW_PROTOCOL"] == "file"
assert os.environ["GIT_TERMINAL_PROMPT"] == "0"

def local(*args):
    return subprocess.check_output(["/usr/bin/git", *args], cwd=here,
        timeout=5, text=True, stderr=subprocess.DEVNULL,
        env=dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_CONFIG_GLOBAL="/dev/null",
                 GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                 GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="local@example.invalid",
                 GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="local@example.invalid"))

if here.name.startswith("page-"):
    assert not any((here / leaf).exists() for leaf in (".git", "memory", "knowledge"))
    assert (here / ".tico-make-page-attempt").read_text() == "page"
    assert all(os.environ[k] == str(here) for k in ("HUB_WORKSPACE", "TICO_PROJECTS_DIR"))
    (here / "draft.html").write_text("private draft")
    key = "page"
else:
    assert here.name == "chat" and (here / ".git").is_dir()
    assert not local("remote")
    assert not (here / "unpublished").exists()
    memory = here / "memory/lesson.md"
    knowledge = here / "knowledge/summary.md"
    assert memory.read_text() == "shared" and knowledge.read_text() == "shared"
    memory.write_text("private change")
    local("add", "--", "memory/lesson.md")
    local("commit", "-qm", "private room note")
    local("revert", "--no-edit", "HEAD")
    assert memory.read_text() == "shared"
    knowledge.write_text("room edit")
    local("add", "--", "knowledge/summary.md")
    local("commit", "-qm", "private room revision")
    (here / "knowledge/loose.md").write_text("private draft")
    assert local("rev-list", "--count", "HEAD").strip() == "4" and not local("remote")
    key = "chat"
(root / ("visited-" + key)).write_text(here.name)
print(json.dumps(dict(type="system", subtype="init", session_id="fixture-" + key)), flush=True)
print(json.dumps(dict(type="result", result="done")), flush=True)
sys.stdin.read()
'''


class Rooms(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.index == 2 or hub.index != len(hub.done):
                return self.answer({})
            key = ("chat", "page")[hub.index]
            hub.index += 1
            claim = dict(id=key, bot="assistant", personal=True, lease_seconds=90,
                         conversation=dict(id="chat", kind="chat", scope="personal", owner_actor="human:fixture"),
                         config=dict(runtime="claude", session="bot"), prompt="local room fixture")
            if key == "page":
                claim["make_page"] = dict(task=dict(id="draft"))
            return self.answer(dict(attempt=claim))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = body["outcome"]
            if len(hub.done) == 2:
                hub.finished.set()
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Rooms) as hub):
        root = Path(tmp)
        repo = root / "projects/bot-assistant"
        for name in ("memory/lesson.md", "knowledge/summary.md"):
            leaf = repo / name
            leaf.parent.mkdir(parents=True)
            leaf.write_text("shared")
        git(root, repo.name, "init", "-q", "-b", "main")
        git(root, repo.name, "add", "--", "memory", "knowledge")
        git(root, repo.name, "commit", "-qm", "shared seed")
        seed = git(root, repo.name, "rev-parse", "HEAD")
        git(root, repo.name, "clone", "--bare", "--no-local", "--", ".", "../comparison.git")
        (repo / "unpublished").write_text("not committed")
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(f"BLOCKED = {BLOCKED!r}\n" + CLAUDE)
        cfg = dict(projects_dir="projects", runner_id="rooms", token="synthetic", keep_warm=True,
                   repos=dict(assistant="projects/bot-assistant"), url=f"http://127.0.0.1:{hub.server_port}")
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.done, hub.index, hub.finished = {}, 0, threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        # Only synthetic placeholders. The parent process gets no ambient
        # account configuration or Git capabilities from the test runner.
        env = dict(PATH="/usr/bin:/bin", HOME=str(root), LANG="C.UTF-8")
        env.update({name: "fixture-only" for name in BLOCKED})
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="")
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL, env=env)
        try:
            assert hub.finished.wait(25), (runner.poll(), hub.index, hub.done)
            assert hub.done == {"chat": "completed", "page": "completed"}, hub.done
            parent = root / ".rattle-personal/rooms/assistant"
            assert (root / "visited-chat").read_text() == "chat"
            assert (root / "visited-page").read_text().startswith("page-")
            deadline = time.monotonic() + 5
            while any(parent.iterdir()) or any((root / "projects/.rattle-worktrees").glob("*.copy")):
                assert time.monotonic() < deadline
                time.sleep(.03)
            for name in ("memory/lesson.md", "knowledge/summary.md"):
                assert (repo / name).read_text() == "shared"
            assert not (repo / "knowledge/loose.md").exists()
            assert (repo / "unpublished").read_text() == "not committed"
            assert git(root, repo.name, "status", "--porcelain") == "?? unpublished\n"
            for target in (repo.name, "comparison.git"):
                assert git(root, target, "rev-parse", "main") == seed
                assert git(root, target, "rev-list", "--all").splitlines() == [seed.strip()]
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("managed personal commits, revert, private page, environment filtering and cleanup passed")
    # Imported late so the shared worktree suite needs no extra entry.
    import chat
    chat.exercise(binary, supervisor)
    chat.refresh(binary, supervisor)
