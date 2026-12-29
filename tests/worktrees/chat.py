"""Successive and simultaneous personal chat clones in real managed turns.

exercise() covers the private copy and what may reach it. refresh() covers the
recent-fetch window for a personal chat. It needs the runner to refresh a
managed base before a personal turn, so its caller must enable it explicitly.
"""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import Endpoint


# The child only reports what it sees. The parent holds every expectation.
PI = r'''
import json, os, pathlib, subprocess, sys, time
root = pathlib.Path(os.environ["HOME"])
here = pathlib.Path.cwd()
assert root.parent == pathlib.Path("/tmp") and root.name.startswith("runner-rattle-")
assert here.is_relative_to(root / ".rattle-personal")

def local(*args):
    return subprocess.run(["/usr/bin/git", *args], cwd=here, timeout=5, text=True, capture_output=True,
        env=dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_CONFIG_GLOBAL="/dev/null",
                 GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file"))

def text(*args):
    done = local(*args)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout.strip()

for line in sys.stdin:
    if json.loads(line).get("type") != "prompt":
        continue
    plan = json.loads((root / "plan.json").read_text())
    objects = here / ".git/objects"
    seen = dict(path=str(here.relative_to(root)), args=sys.argv[1:],
        head=text("rev-parse", "HEAD"), remotes=text("remote"),
        status=text("status", "--porcelain", "--ignored"),
        alternates=os.path.lexists(objects / "info/alternates"),
        links=max(f.stat().st_nlink for f in objects.rglob("*") if f.is_file()),
        files={f.name: f.read_text() for f in here.iterdir() if f.is_file()},
        has={name: local("cat-file", "-e", oid).returncode == 0 for name, oid in plan["probes"].items()})
    (root / f"live-{plan['round']}-{here.name}").touch()
    until = time.monotonic() + 15
    while not all((root / f"live-{plan['round']}-{room}").exists() for room in plan["rooms"]):
        assert time.monotonic() < until, "another room did not start"
        time.sleep(.01)
    # Leave every kind of change behind for the next turn in this room.
    sessions = pathlib.Path(sys.argv[sys.argv.index("--session-dir") + 1]).resolve(strict=True)
    assert sessions == here / "runtime/pi-sessions/assistant" and not any(sessions.iterdir())
    (sessions / "thread-1.jsonl").write_text("saved")
    (here / "AGENTS.md").write_text("changed by the last turn\n")
    (here / "left.txt").write_text("left by the last turn\n")
    (here / "index.txt").write_text("staged by the last turn\n")
    text("add", "--", "index.txt")
    (root / f"seen-{plan['round']}-{here.name}").write_text(json.dumps(seen))
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
'''


class Chats(Endpoint):
    def do_GET(self):
        self.answer(self.server.assigned if self.path.endswith("/runners/assignments") else [])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=2))
        if self.path.endswith("/jobs/claim"):
            try:
                attempt = hub.jobs.get(timeout=.5)
            except queue.Empty:
                attempt = None
            try:
                return self.answer(dict(attempt=attempt) if attempt else {})
            except (BrokenPipeError, ConnectionResetError):
                # Only an idle claim may outlive the runner at shutdown.
                assert attempt is None
                return
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = body["outcome"]
        self.answer({})


def wait(check, detail):
    until = time.monotonic() + 20
    while not check():
        assert time.monotonic() < until, detail()
        time.sleep(.02)


class Runner:
    """One runner process over a generated root, driven a round at a time."""

    def __init__(self, root, hub, binary, supervisor, name, **settings):
        self.root, self.hub, self.name = root, hub, name
        config = dict(projects_dir="projects", runner_id=name, token="synthetic", capacity=2,
                      repos=dict(assistant="projects/bot-assistant"),
                      url=f"http://127.0.0.1:{hub.server_port}", **settings)
        (root / "runner.json").write_text(json.dumps(config))
        hub.jobs, hub.done = queue.Queue(), {}
        self.proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                     stdout=subprocess.DEVNULL)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.proc.terminate()
        assert self.proc.wait(timeout=10) == 0

    def turn(self, label, *rooms, probes=None, generation=None):
        """Run one turn per room at the same time. Return what each child saw."""
        plan = dict(round=label, rooms=rooms, probes=probes or {})
        (self.root / "plan.json").write_text(json.dumps(plan))
        names = {room: f"{label}-{room}" for room in rooms}
        for room, aid in names.items():
            # The claim still lists the shared checkout, as the hub would.
            attempt = dict(id=aid, bot="assistant", personal=True, lease_seconds=90,
                conversation=dict(id=room, kind="chat", scope="personal", owner_actor="human:fixture"),
                message=dict(body="local room fixture", from_actor="human:fixture"),
                worktrees=[dict(path="bot-assistant")], config=dict(runtime="pi", session="bot"),
                prompt="local room fixture")
            if generation is None:
                attempt.update(lane="task:" + room, task=dict(id=room))
            else:
                # A taskless chat message, which may start on a recent fetch.
                attempt["generation"] = generation
            self.hub.jobs.put(attempt)
        wait(lambda: all(aid in self.hub.done for aid in names.values()),
             lambda: (label, self.proc.poll(), self.hub.done))
        assert all(self.hub.done[aid] == "completed" for aid in names.values()), self.hub.done
        # A later claim for the room is offered only once its copy is gone.
        folder = self.root / ".rattle-personal" / self.name / "assistant"
        records = self.root / "projects/.rattle-worktrees"
        wait(lambda: not any(folder.iterdir()) and not any(records.glob("*.copy")),
             lambda: (label, "a private copy was kept"))
        return [json.loads((self.root / f"seen-{label}-{room}").read_text()) for room in rooms]


def clean(seen, runner, room, head):
    """The room's own copy at the shared commit, with nothing else in it."""
    assert seen["path"] == f".rattle-personal/{runner}/assistant/{room}", seen["path"]
    assert seen["head"] == head and seen["remotes"] == "" and seen["status"] == "", seen
    assert not seen["alternates"] and seen["links"] == 1, seen
    assert seen["files"]["AGENTS.md"] == "# Assistant\n"
    assert not {"left.txt", "index.txt", "staged.txt", "old.txt"} & set(seen["files"]), seen["files"]
    # Neither the claim nor its worktrees grant the shared checkout.
    assert not any("bot-assistant" in arg for arg in seen["args"]), seen["args"]


def start(root):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)


def commit(root, leaf, name, content, label):
    (root / "projects" / leaf / name).write_text(content)
    git(root, leaf, "add", "--", name)
    git(root, leaf, "commit", "-qm", label)
    return git(root, leaf, "rev-parse", "HEAD").strip()


def copies(root, hub, binary, supervisor):
    leaf = "bot-assistant"
    main = root / "projects" / leaf
    main.mkdir(parents=True)

    def run(*args):
        return git(root, leaf, *args).strip()

    run("init", "-q", "-b", "main")
    head = commit(root, leaf, "AGENTS.md", "# Assistant\n", "start")
    # An object no branch reaches: another chat's file, staged then dropped.
    (main / "staged.txt").write_text("first draft\n")
    run("add", "--", "staged.txt")
    staged = run("rev-parse", ":staged.txt")
    run("reset", "-q")
    (main / "staged.txt").unlink()
    run("checkout", "-qb", "old")
    commit(root, leaf, "old.txt", "second branch\n", "old")
    old = run("rev-parse", "HEAD:old.txt")
    run("checkout", "-q", "main")
    probes = dict(staged=staged, old=old)

    with Runner(root, hub, binary, supervisor, "chats") as runner:
        first, = runner.turn("first", "c1", probes=probes)
        clean(first, "chats", "c1", head)
        assert first["has"] == dict(staged=False, old=True), first["has"]
        loose = main / ".git/objects" / head[:2] / head[2:]
        assert loose.stat().st_nlink == 1

        # Two rooms at once, after the shared checkout moved and lost a branch.
        run("branch", "-qD", "old")
        head = commit(root, leaf, "new.txt", "since\n", "since")
        both = runner.turn("both", "c1", "c2", probes=probes)
        for seen, room in zip(both, ("c1", "c2")):
            clean(seen, "chats", room, head)
            assert seen["files"]["new.txt"] == "since\n"
            assert seen["has"] == dict(staged=False, old=False), seen["has"]
        assert both[0]["path"] == first["path"] != both[1]["path"]
        # The deleted objects still exist in the shared checkout itself.
        for oid in probes.values():
            run("cat-file", "-e", oid)

        run("tag", "-a", "v1", "-m", "release")
        probes = dict(tag=run("rev-parse", "v1"))
        tagged, = runner.turn("tagged", "c1", probes=probes)
        clean(tagged, "chats", "c1", head)
        assert tagged["has"] == dict(tag=True)

        # A deleted tag, and a blob an interrupted writer left unnamed.
        run("tag", "-d", "v1")
        (root / "left-behind.txt").write_text("cut off\n")
        probes["blob"] = run("hash-object", "-w", str(root / "left-behind.txt"))
        untagged, = runner.turn("untagged", "c1", probes=probes)
        clean(untagged, "chats", "c1", head)
        assert untagged["has"] == dict(tag=False, blob=False), untagged["has"]

        # A detached shared HEAD is copied at that commit, not at a branch.
        run("checkout", "-q", "--detach")
        detached = commit(root, leaf, "detached.txt", "apart\n", "apart")
        apart, = runner.turn("apart", "c1")
        clean(apart, "chats", "c1", detached)
        assert apart["files"]["detached.txt"] == "apart\n"
        run("checkout", "-q", "main")

    # Another runner of the same workspace has its own path for the room.
    with Runner(root, hub, binary, supervisor, "other") as runner:
        other, = runner.turn("other", "c1")
        clean(other, "other", "c1", head)
        assert other["path"] != first["path"]
    assert run("rev-parse", "HEAD") == head and run("status", "--porcelain", "--ignored") == ""
    assert (main / "AGENTS.md").read_text() == "# Assistant\n"


def fetches(root, hub, binary, supervisor):
    source, leaf = "source", "bot-assistant"
    main = root / "projects" / leaf
    (root / "projects" / source).mkdir(parents=True)
    git(root, source, "init", "-q", "-b", "main")
    head = commit(root, source, "AGENTS.md", "# Assistant\n", "start")
    git(root, source, "clone", "-q", "--no-local", "--", ".", f"../{leaf}")
    git(root, leaf, "remote", "remove", "origin")
    (main / ".git/rattle-managed").write_text(f"projects/{source}\n{head}\n")
    hub.assigned = [dict(runner_id="recent", state="active", bot="assistant", config=dict(runtime="pi"))]

    def staged():
        return git(root, leaf, "for-each-ref", "--format=%(objectname)", "refs/rattle/fetched").strip()

    with Runner(root, hub, binary, supervisor, "recent", sync_bots=True, synthetic_turn_fetch=True,
                bot_sources=dict(assistant=f"projects/{source}")) as runner:
        # With no recent fetch, the first chat fetches before it is copied.
        first = commit(root, source, "first.md", "elsewhere\n", "first")
        seen, = runner.turn("fetched", "c1", generation=1)
        clean(seen, "recent", "c1", first)
        assert "first.md" in seen["files"] and (main / "first.md").is_file()

        # Moments later a chat starts on that fetch and fetches behind it.
        late = commit(root, source, "late.md", "elsewhere\n", "late")
        seen, = runner.turn("skipped", "c1", generation=1)
        clean(seen, "recent", "c1", first)
        assert "late.md" not in seen["files"]
        wait(lambda: staged() == late, lambda: "the later revision was not fetched behind the chat")
        assert not (main / "late.md").exists()

        # A new claim generation ends the window. The next chat fetches first.
        paused = commit(root, source, "paused.md", "elsewhere\n", "paused")
        seen, = runner.turn("again", "c1", generation=2)
        clean(seen, "recent", "c1", paused)
        assert {"late.md", "paused.md"} <= set(seen["files"]) and (main / "paused.md").is_file()
    rows = [json.loads(row) for row in (root / "state-recent/flight.ndjson").read_text().splitlines()]
    markers = {row["attempt"]: set(row["phases"]) & {"fetched_first", "fetch_skipped"}
               for row in rows if row["kind"] == "runner.turn"}
    assert markers == {"fetched-c1": {"fetched_first"}, "skipped-c1": {"fetch_skipped"},
                       "again-c1": {"fetched_first"}}, markers


def serve(case, binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Chats) as hub):
        hub.jobs, hub.done, hub.assigned = queue.Queue(), {}, []
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        try:
            start(Path(tmp))
            case(Path(tmp), hub, binary, supervisor)
        finally:
            hub.shutdown()


def exercise(binary, supervisor):
    serve(copies, binary, supervisor)
    print("personal chat copies in one room, two rooms at once and a second runner passed")


def refresh(binary, supervisor):
    serve(fetches, binary, supervisor)
    print("personal chat fetch window and fetch behind the turn passed")
