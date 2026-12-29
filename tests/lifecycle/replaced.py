"""Replace a kept fake Claude only after the previous process has gone."""
import fcntl
import json
from pathlib import Path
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
THREAD = "demo-kept"

# Every process holds the same advisory lock for its whole life. A successor
# started before its predecessor has gone cannot take it, and its turn fails.
CHILD = r'''
import fcntl, json, os, sys, time
from pathlib import Path

folder = Path(__file__).parent
held = (folder / "held").open("a")
fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

def note(*row):
    with (folder / "trace").open("a") as trace:
        print(json.dumps([row[0], os.getpid(), *row[1:]]), file=trace)

def emit(**row):
    print(json.dumps(row), flush=True)

resumed = "--resume" in sys.argv
thread = sys.argv[sys.argv.index("--resume" if resumed else "--session-id") + 1]
note("start", os.stat(".").st_ino, resumed, thread)
racing = raced = False
for line in sys.stdin:
    row = json.loads(line)
    if row["type"] == "control_request":
        # The turn ends by itself as the stop arrives, which goes unanswered.
        assert racing and row["request"]["subtype"] == "interrupt"
        racing, raced = False, True
        emit(type="result", subtype="success", result="race")
        continue
    name = row["message"]["content"][0]["text"].split()[-1]
    note("prompt", name)
    emit(type="system", subtype="init", session_id=thread)
    emit(type="user", isReplay=True, uuid=row["uuid"], session_id=thread)
    emit(type="assistant", message=dict(id=name, role="assistant", content=[dict(type="text", text=name)]))
    racing = name == "race"
    if not racing:
        emit(type="result", subtype="success", result=name)
if raced:
    time.sleep(.3)
    note("exit")
'''


def git(folder, *args):
    # Fixed dates give the replacement the same commit as the original.
    date = "2024-01-01T00:00:00Z"
    return subprocess.check_output(["/usr/bin/git", *args], cwd=folder, timeout=5, text=True,
        env=dict(PATH="/usr/bin:/bin", HOME=str(folder), GIT_CONFIG_GLOBAL="/dev/null",
                 GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
                 GIT_AUTHOR_EMAIL="local@example.invalid", GIT_COMMITTER_EMAIL="local@example.invalid",
                 GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)).strip()


def generate(folder):
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "commit", "--allow-empty", "-qm", "seed")
    return folder.stat().st_ino, git(folder, "rev-parse", "HEAD")


def occupied(path):
    with path.open() as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([] if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and len(hub.claimed) < len(hub.names) and len(hub.claimed) == len(hub.done):
            name = hub.names[len(hub.claimed)]
            hub.claimed.append(name)
            last = name == "next"
            config = dict(runtime="claude")
            if hub.change == "effort":
                config["reasoning_effort"] = "high" if last else "low"
            attempt = dict(id=name, bot="demo", thread_id=THREAD, prompt=name, config=config,
                           lease_seconds=90, run_timings=True, run_timings_turn=True)
            if hub.change == "revision":
                # An inert plan label only. The sign-in changes, not the plan.
                attempt["synthetic_subscription"] = dict(synthetic=True, kind="claude_login", runtime="claude",
                                                         id="plan", revision=4 if last else 3)
            return self.reply(dict(attempt=attempt))
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if op == "renew":
            answered = aid == "race" and hub.answered
            return self.reply(dict(lease_seconds=90, **(dict(stop=True) if answered else {})))
        if op == "events":
            if aid == "race" and any(e["kind"] == "message" for e in body["events"]):
                hub.answered = True
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "inputs":
            return self.reply(dict(messages=[]))
        if op == "complete" and aid not in hub.done:
            if aid == hub.names[-2]:
                hub.kept = occupied(hub.root / "fake/held")
                if hub.change == "folder":
                    # Keep the original so its inode cannot be used again.
                    hub.checkout.rename(hub.root / "original")
                    hub.copies.append(generate(hub.checkout))
            hub.done[aid] = body
        self.reply({})


def exercise(root, hub, change):
    race = change == "race"
    hub.root, hub.change, hub.checkout = root, change, root / "projects/bot-demo"
    hub.names = ["race", "next"] if race else ["first", "same", "next"]
    hub.claimed, hub.done, hub.kept, hub.answered = [], {}, None, False
    hub.copies = [generate(hub.checkout)]
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(CHILD)
    (root / "runner.json").write_text(json.dumps(dict(
        url=f"http://127.0.0.1:{hub.server_port}", runner_id="replaced", projects_dir="projects",
        repos=dict(demo="projects/bot-demo"), keep_warm=True, capacity=1, synthetic_renew_ms=75)))
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    with hub.run(args, change) as runner:
        deadline = time.monotonic() + 20
        while len(hub.done) < len(hub.names):
            assert runner.poll() is None and time.monotonic() < deadline, (change, hub.claimed, hub.done)
            time.sleep(.02)
    trace = [json.loads(line) for line in (root / "fake/trace").read_text().splitlines()]
    outcomes = {name: hub.done[name]["outcome"] for name in hub.names}
    assert outcomes == {name: "interrupted" if name == "race" else "completed" for name in hub.names}, (change, outcomes)
    assert {name: hub.done[name]["timings"]["warm"] for name in hub.names} == {
        name: name == "same" for name in hub.names}, (change, trace)
    starts = [row for row in trace if row[0] == "start"]
    assert len(starts) == 2 and starts[0][1] != starts[1][1], (change, trace)
    # The successor resumes the saved session with only its own message.
    assert [row[3:] for row in starts] == [[False, THREAD], [True, THREAD]], (change, trace)
    old, new = starts[0][1], starts[1][1]
    prompts = [row[1:] for row in trace if row[0] == "prompt"]
    assert prompts == [[old, name] for name in hub.names[:-1]] + [[new, "next"]], (change, trace)
    if race:
        assert hub.answered and not hub.kept
        assert [row[0] for row in trace] == ["start", "prompt", "exit", "start", "prompt"], trace
        assert trace[2][1] == old, trace
    else:
        assert hub.kept, (change, "the earlier process was not kept")
    inodes = [copy[0] for copy in hub.copies]
    if change == "folder":
        assert inodes[0] != inodes[1] and hub.copies[0][1] == hub.copies[1][1], hub.copies
    assert [row[2] for row in starts] == [inodes[0], inodes[-1]], (change, inodes, trace)


for change in ("effort", "folder", "revision", "race"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-replaced-", dir="/tmp") as tmp:
        with Fixture(("127.0.0.1", 0), Hub) as server:
            exercise(Path(tmp), server, change)
    print("Kept Claude replaced after exit:", change)
