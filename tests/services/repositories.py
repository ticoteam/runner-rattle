"""Observe heads and upstreams from generated roots in one managed heartbeat."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply(self.server.bots if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.reply({}) and self.path.endswith("/runners/heartbeat"):
            self.server.beats.append(body)


def exercise(root, hub):
    hub.bots, hub.beats = [], []
    projects = root / "projects"
    projects.mkdir()
    env = dict(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.test",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.test")

    def git(path, *args):
        return subprocess.run(["/usr/bin/git", *args], cwd=path, env=env, capture_output=True,
                              timeout=8, text=True, check=True).stdout.strip()

    def assign(bot, **spec):
        hub.bots.append(dict(bot=bot, config=dict(runtime="codex", **spec),
                             runner_id="fixture", state="active", mail_agent=True))

    def checkout(folder, instructions):
        path = projects / folder
        path.mkdir()
        (path / "AGENTS.md").write_text(instructions)
        return path

    expected = {}
    for name in ("empty", "local", "tracking", "detached", "ahead", "packed"):
        assign(name)
        path = checkout("bot-" + name, name)
        git(path, "init", "-q", "-b", "main")
        if name != "empty":
            git(path, "commit", "--allow-empty", "-qm", "first")
        if name not in ("empty", "local"):
            git(path, "remote", "add", "origin", ".")
            git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
            git(path, "branch", "--set-upstream-to=origin/main")
        if name == "detached":
            git(path, "checkout", "-q", "--detach")
        if name == "ahead":
            git(path, "commit", "--allow-empty", "-qm", "second")
            assert git(path, "rev-parse", "HEAD") != git(path, "rev-parse", "@{u}")
        if name == "packed":
            git(path, "pack-refs", "--all")
        expected[name] = ("" if name == "empty" else git(path, "rev-parse", "HEAD"),
                          name in ("tracking", "ahead", "packed"))
    assign("named", folder="bot-tracking")
    assign("shared", shared_from="tracking", repo="fixture/bot-tracking.git")
    assign("bound", shared_from="explicit", repo="fixture/bot-local.git")
    for name in ("named", "shared", "bound"):
        expected[name] = expected["tracking"]
    protected = root / "repository-fixture/protected"
    (protected / "templates").mkdir(parents=True)
    (protected / "AGENTS.md").write_text("ignored-protected-root")
    (protected / "templates/AGENTS.md").write_text("ignored-protected-child")
    for name in ("alias", "bot-named-link", "bot-source"):
        (projects / name).symlink_to(protected, target_is_directory=True)
    blocked = ("guard", "guard-named", "guard-shared", "direct")
    for name in blocked:
        checkout("bot-" + name, "ignored-default")
    assign("guard")
    assign("guard-named", folder="bot-named-link")
    assign("guard-shared", shared_from="source", repo="fixture/bot-source.git")
    assign("direct")
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", projects_dir="projects", runner_id="fixture",
               runtimes=dict(codex=dict(installed=True, authenticated="ready")),
               repos=dict(explicit="projects/bot-tracking", guard="projects/alias/templates",
                          direct="repository-fixture/protected"), revisions=dict(local="obsolete"),
               published=dict(local=True))
    (root / "runner.json").write_text(json.dumps(cfg))
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    with hub.run(args, "repository-status") as proc:
        deadline = time.monotonic() + 15
        while not hub.beats:
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(.02)
    body = hub.beats[0]
    rows = body["readiness"]["bots"]
    for bot, pair in expected.items():
        row = rows[bot]
        assert row["repository_present"] and row["ready"], bot
        assert (row["repository_revision"], row["published"]) == pair, bot
    for bot in blocked:
        row = rows[bot]
        assert not row["ready"] and not row["repository_present"] and not row["repository_revision"]
        assert "Unsafe or protected checkout path" in row["problems"]
    for key in ("agent_instructions", "mail_agent_instructions"):
        assert not set(blocked).intersection(body[key])
        assert all(body[key][name] == "tracking" for name in ("named", "shared", "bound"))
    assert "ignored-" not in json.dumps(body)


with tempfile.TemporaryDirectory(prefix="runner-rattle-report-", dir="/tmp") as tmp:
    with Fixture(("127.0.0.1", 0), Hub) as server:
        exercise(Path(tmp), server)
print("Readiness reported generated checkout revisions and tracking, rejecting protected aliases")
