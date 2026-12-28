"""A call's main lane turn publishes its memory to a sealed local receiver."""
import fcntl
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint


# Each job runs alone. The lane, not the call, selects publication.
JOBS = (("call", "ops"), ("plain", "ops"), ("task", "ops"), ("failed", "ops"),
        ("secret", "vault"), ("code", "mixed"), ("diverged", "apart"),
        ("held", "later"), ("retry", "later"))
CALLS = ("call", "task", "failed", "secret", "code", "diverged", "held")
WITHHELD = ["secret", "code", "diverged", "held"]
BODY = "Remember to check the runbook."
CLAUDE = r'''
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
here = pathlib.Path.cwd()
assert root.parent == pathlib.Path("/tmp") and root.name.startswith("runner-rattle-")
key, bot = (root / "job").read_text().split()
assert here == root / "projects" / ("sessions/bot-ops/task" if key == "task" else "bot-" + bot)
line = sys.stdin.readline()
assert json.loads(line)["type"] == "user" and "Remember to check the runbook." in line
if key != "retry":
    (here / "memory").mkdir(exist_ok=True)
    text = "password=synthetic-value" if key == "secret" else "rewritten by " + key
    (here / "memory/learnings.md").write_text(text)
print(json.dumps(dict(type="system", subtype="init", session_id="fixture-" + key)), flush=True)
print(json.dumps(dict(type="result", result="synthetic", is_error=key == "failed")), flush=True)
sys.stdin.read()
'''


def receiver(bot):
    return ".rattle-published/bot-" + bot


class Calls(Endpoint):
    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, start_places=True))
        if self.path.endswith("/jobs/claim"):
            if hub.index == len(JOBS) or hub.index != len(hub.done):
                return self.answer({})
            key, bot = JOBS[hub.index]
            hub.index += 1
            (hub.root / "job").write_text(f"{key} {bot}")
            if key == "held":
                hub.permit = (hub.root / "projects/.rattle-publish-permit").open("ab")
                fcntl.flock(hub.permit, fcntl.LOCK_EX)
            message = dict(id="request-" + key, body=BODY, from_actor="human:fixture")
            room = "chat:" + key
            if key in CALLS:
                message["refs"] = dict(live_meeting=dict(meeting_id=key, turn_id="turn"))
                room = "live-meeting:" + key
            attempt = dict(id=key, bot=bot, lane="main", lease_seconds=90, config=dict(runtime="claude"),
                           conversation=dict(id="c-" + key, kind="chat", room_key=room), message=message)
            if key == "task":
                attempt.update(lane="task:task", task=dict(id="task"),
                               start_reserved=True, start_reservation_seconds=180)
            return self.answer(dict(attempt=attempt))
        if self.path.endswith("/start-place"):
            return self.answer(dict(reserved=True))
        if self.path.endswith("/renew"):
            return self.answer(dict(lease_seconds=90))
        key = self.path.split("/")[-2]
        if self.path.endswith("/events"):
            for row in body["events"]:
                text = row["payload"].get("text", "") if row["kind"] == "diagnostic" else ""
                if text.startswith("Local notes "):
                    hub.warnings.append((key, "not published" in text))
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            if key not in hub.done:
                bot = dict(JOBS)[key]
                hub.local[key] = git(hub.root, "bot-" + bot, "rev-parse", "HEAD")
                hub.remote[key] = git(hub.root, receiver(bot), "rev-parse", "refs/heads/main")
                if key == "held":
                    hub.permit.close()
                hub.done[key] = body["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def prepare(root, bot):
    """One generated repository, its bare receiver and their matching seals."""
    base = root / "projects" / ("bot-" + bot)
    base.mkdir(parents=True)
    (base / "AGENT.md").write_text("# Fixture\n")
    git(root, base.name, "init", "-q", "-b", "main")
    git(root, base.name, "add", "--", "AGENT.md")
    git(root, base.name, "commit", "-qm", "start")
    leaf = receiver(bot)
    bare = root / "projects" / leaf
    bare.mkdir(parents=True)
    git(root, leaf, "init", "-q", "--bare", "-b", "main")
    git(root, leaf, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--",
        "../../bot-" + bot, "refs/heads/main:refs/heads/main")
    admin, dest = (base / ".git").stat(), bare.stat()
    owner = dict(runner="calls", bot=bot, admin=f"{admin.st_dev}-{admin.st_ino}")
    (base / ".git/rattle-notes").write_text(json.dumps(owner))
    seal = json.dumps(dict(owner, destination=f"{dest.st_dev}-{dest.st_ino}"))
    for folder in (base / ".git", bare):
        (folder / "rattle-publish").write_text(seal)
    return git(root, base.name, "rev-parse", "HEAD")


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Calls) as hub):
        root = hub.root = Path(tmp)
        bots = list(dict.fromkeys(bot for _, bot in JOBS))
        seeds = {bot: prepare(root, bot) for bot in bots}
        # Work outside the note folders must never leave with a memory commit.
        (root / "projects/bot-mixed/code.txt").write_text("local only")
        git(root, "bot-mixed", "add", "--", "code.txt")
        git(root, "bot-mixed", "commit", "-qm", "local code")
        other = git(root, receiver("apart"), "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "elsewhere").strip()
        git(root, receiver("apart"), "update-ref", "refs/heads/main", other)
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        cfg = dict(projects_dir="projects", runner_id="calls", token="synthetic",
                   repos={bot: "projects/bot-" + bot for bot in bots}, url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_note_commits=True, synthetic_session_checkouts=True,
                   synthetic_session_waits=True, synthetic_initial_publication=True)
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.index, hub.done, hub.warnings, hub.permit = 0, {}, [], None
        hub.local, hub.remote, hub.finished = {}, {}, threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(45), (runner.poll(), hub.index, hub.done)
            for key, _ in JOBS:
                assert hub.done[key] == ("failed" if key == "failed" else "completed"), hub.done
            assert hub.warnings == [(key, True) for key in WITHHELD], hub.warnings

            # The pinned case, followed by an ordinary turn on the same lane.
            ops = receiver("ops")
            for key, parent in (("call", seeds["ops"]), ("plain", hub.local["call"])):
                assert hub.remote[key] == hub.local[key] != parent, key
                head = hub.remote[key].strip()
                assert git(root, ops, "rev-parse", head + "^") == parent
                assert git(root, ops, "show", head + ":memory/learnings.md") == "rewritten by " + key
                assert git(root, ops, "show", "--name-only", "--format=", head).split() == ["memory/learnings.md"]
                assert git(root, ops, "log", "-1", "--format=%B", head).strip() == (
                    f"Memory from run {key}\n\nTico-Run: {key}")

            # A task turn keeps its commit on its own local branch, even for a
            # call. A failed call commits and publishes nothing.
            for key in ("task", "failed"):
                assert hub.local[key] == hub.remote[key] == hub.remote["plain"], key
            session = "sessions/bot-ops/task"
            assert git(root, session, "rev-parse", "HEAD^") == hub.remote["plain"]
            assert git(root, session, "show", "HEAD:memory/learnings.md") == "rewritten by task"
            assert git(root, ops, "for-each-ref", "--format=%(refname)").split() == ["refs/heads/main"]
            assert (root / "projects/bot-ops/memory/learnings.md").read_text() == "rewritten by failed"

            # Every refusal leaves the receiver alone and keeps the commit.
            for key in WITHHELD:
                bot = dict(JOBS)[key]
                expected = other if key == "diverged" else seeds[bot].strip()
                assert hub.remote[key].strip() == expected, key
                assert hub.local[key] != hub.remote[key]
                subject = git(root, "bot-" + bot, "log", "-1", "--format=%s", hub.local[key].strip())
                assert subject.strip() == "Memory from run " + key
            # The next turn has no new notes and publishes the retained commit.
            assert hub.local["retry"] == hub.local["held"] == hub.remote["retry"]
            assert not any(git(root, leaf, "remote") for bot in bots for leaf in ("bot-" + bot, receiver(bot)))
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("main lane call memory published, with task, failure, secret, code, divergence and retry controls passed")
