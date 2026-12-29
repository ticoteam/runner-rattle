"""Managed pre-turn refresh and refusal checks in disposable generated repositories."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint

JOBS = ["move", "repeat", "single", "dirty", "staged", "owner", "link", "hooks"]
CHILD = r'''
from pathlib import Path
import json, os, sys
base = Path.cwd()
assert json.loads(sys.stdin.readline())["type"] == "user"
body = (base / "AGENTS.md").read_text()
assert body.startswith("Original\n\nExtra\n") and body.count("<!-- tico:standing") == 1
assert (base / "memory/archive/state.md").read_text() == "past\n\nrecent"
for name in ("AGENT.md", "CLAUDE.md", "state.md"):
    assert not (base / name).exists()
with (Path(os.environ["HOME"]) / "seen").open("a") as f:
    print("single" if "You keep no memory" in body else "memory", file=f)
print(json.dumps(dict(type="system", subtype="init", session_id="fixture-static")), flush=True)
print(json.dumps(dict(type="result", result="synthetic", is_error=False)), flush=True)
sys.stdin.read()
'''


class Hub(Endpoint):
    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.sent == len(JOBS) or hub.sent != len(hub.done):
                return self.answer({})
            key = JOBS[hub.sent]
            hub.sent += 1
            return self.answer(dict(attempt=dict(id=key, lane="main", bot="move" if key == "repeat" else key,
                prompt="synthetic", lease_seconds=90, config=dict(runtime="claude", stateless=key == "single"))))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = data["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def seed(root, key):
    leaf = "bot-" + key
    base = root / "projects" / leaf
    (base / "memory/archive").mkdir(parents=True)
    for path, text in {"AGENT.md": "Original\n", "AGENTS.md": "Extra\n", "CLAUDE.md": "Read AGENT.md",
                       "state.md": "recent", "memory/archive/state.md": "past", "code": "seed"}.items():
        (base / path).write_text(text)
    git(root, leaf, "init", "-q", "-b", "main")
    git(root, leaf, "add", "--", ".")
    git(root, leaf, "commit", "-qm", "original")
    admin = (base / ".git").stat()
    (base / ".git/rattle-standing").write_text(json.dumps(dict(
        runner="fixture", bot="other" if key == "owner" else key, admin=f"{admin.st_dev}-{admin.st_ino}")))
    (base / "code").write_text("index")
    git(root, leaf, "add", "--", "code")
    (base / "code").write_text("working")
    if key in ("dirty", "staged"):
        (base / "AGENTS.md").write_text("human")
        if key == "staged":
            git(root, leaf, "add", "--", "AGENTS.md")
    if key == "link":
        (base / "AGENT.md").unlink()
        (base / "AGENT.md").symlink_to(root / "protected")
    if key == "hooks":
        (base / ".git/hooks/pre-commit").write_text("occupied")
    return "projects/" + leaf


with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
      ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub):
    root = Path(tmp)
    (root / "protected").write_text("private")
    repos = {key: seed(root, key) for key in JOBS if key != "repeat"}
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(CHILD)
    (root / "runner.json").write_text(json.dumps(dict(projects_dir="projects", runner_id="fixture",
        token="synthetic", repos=repos, url=f"http://127.0.0.1:{hub.server_port}", capacity=1,
        synthetic_standing=True, synthetic_session_checkouts=True)))
    hub.sent, hub.done, hub.finished = 0, {}, threading.Event()
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
    runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", sys.argv[1], "run"],
                              stdout=subprocess.DEVNULL)
    try:
        assert hub.finished.wait(45), (runner.poll(), hub.sent, hub.done)
    finally:
        if runner.poll() is None:
            runner.terminate()
        code = runner.wait(timeout=12)
        hub.shutdown()
    assert code == 0 and hub.done == {k: "completed" if k in JOBS[:3] else "failed" for k in JOBS}, (code, hub.done)
    assert (root / "seen").read_text().splitlines() == ["memory", "memory", "single"]
    assert (root / "protected").read_text() == "private"
    for key, folder in repos.items():
        base = root / folder
        assert git(root, base.name, "show", "HEAD:code") == "seed"
        assert git(root, base.name, "show", ":code") == "index"
        assert (base / "code").read_text() == "working"
        history = git(root, base.name, "log", "--format=%s").splitlines()
        if key in ("move", "single"):
            assert history == ["Instructions: AGENTS.md with Tico's standing section", "original"]
            assert git(root, base.name, "show", "HEAD:memory/archive/state.md") == "past\n\nrecent"
        else:
            assert history == ["original"] and (base / "state.md").read_text() == "recent"
            if key in ("staged", "dirty"):
                assert (base / "AGENTS.md").read_text() == "human"
    print("Managed standing refresh, idempotent repeat, stateless, five refusals and unrelated index preserved")
