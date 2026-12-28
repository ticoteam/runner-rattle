"""Synthetic Antigravity child output, stalled exit, plan home and room copy.

Emit only case names and fixed assertions. Every process, lock, repository and
file is created below one disposable root.

The engine launches a new child for each managed plan turn and each personal
turn. The warm plan case therefore drives the provider host directly, and the
personal case covers the room copy without claiming process reuse.
"""
import fcntl
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from uuid import uuid4

from replay import compare, fake
from threads import ROOT, Handler
from wire import validate_completion, validate_events, validate_start

STATE = "state-lifetime"
COPY = ".rattle-personal/lifetime/assistant/chat"
PLAN = dict(id="plan", runtime="antigravity", kind="antigravity_login", revision=7, synthetic=True)
CHILD = r'''
from pathlib import Path
import fcntl, json, os, signal, subprocess, sys

root = Path(os.environ["HOME"])
launch = (root / "case").read_text()
home = root / sys.argv[sys.argv.index("--gemini-dir") + 1]
kept = None

def publish(name, text):
    pending = root / "pending"
    pending.write_text(text)
    os.replace(pending, root / name)

def term(*_):
    # Record the request and stay alive. Only KILL ends this child.
    (root / ("term-" + launch)).write_text("present" if kept and kept.exists() else "absent")

signal.signal(signal.SIGTERM, term)
held = open(root / ("held-" + launch), "w")
fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

def emit(**frame):
    print(json.dumps(frame), flush=True)

def note(name, **row):
    with (root / name).open("a") as log:
        print(json.dumps(row), file=log)

def git(*args):
    return subprocess.run(["/usr/bin/git", *args], timeout=5, text=True, capture_output=True)

def room():
    # Look for what the previous turn left in this room, then leave the same.
    here = Path.cwd()
    left = [(here / "litter.txt").exists(), bool(git("branch", "--list", "turn-left").stdout.strip()),
            bool(git("config", "--local", "tico.left").stdout.strip())]
    (here / "litter.txt").write_text("left by a turn")
    assert git("branch", "turn-left").returncode == 0
    assert git("config", "--local", "tico.left", "yes").returncode == 0
    return dict(cwd=str(here.relative_to(root)), left=left)

for line in sys.stdin:
    req = json.loads(line)
    method, reply = req["method"], {}
    if method == "initialize":
        # Blank lines and plain text may precede any answer.
        print("\n  \nFixture notice", flush=True)
        reply = dict(agentCapabilities=dict(sessionCapabilities=dict(resume={})))
    elif method in ("session/new", "session/resume"):
        assert method == "session/new" or req["params"]["sessionId"] == "active"
        note("sessions", case=launch, method=method)
        model = dict(id="model", type="select", currentValue="gemini-4-neon", options=[dict(value="gemini-4-neon")])
        reply = dict(sessionId="active", configOptions=[model])
    elif method == "session/prompt":
        case = (root / "case").read_text()
        if case == "partial":
            # The output ends inside a line. Its text must still be read.
            sys.stdout.write("\n  \nError: RESOURCE_EXHAUSTED (code 429): Quota exhausted")
            sys.stdout.flush()
            os._exit(7)
        row = dict(case=case, pid=os.getpid(), home=home.name)
        if case.startswith("plan-"):
            kept = home / "fixture-format"
            row["format"] = kept.read_text()
            row["inode"] = home.stat().st_ino
            row["homes"] = len(list(home.parent.glob("acp-plan-*")))
        if case.startswith("room-"):
            kept = Path.cwd() / ".git/HEAD"
            row.update(room())
        if kept:
            publish("owned-" + launch, str(kept.relative_to(root)))
        note("prompts", **row)
        emit(method="session/update", params=dict(sessionId="active", update=dict(
            sessionUpdate="agent_message_chunk", content=dict(type="text", text="answer"))))
        reply = dict(stopReason="end_turn")
    if "id" in req:
        emit(id=req["id"], result=reply)
# The closed pipe is ignored too.
while True:
    signal.pause()
'''


def homes(root):
    return list((root / STATE).glob("acp-plan-*"))


def free(path):
    with path.open() as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def watch(root):
    """A private home or room copy must outlive the child that uses it."""
    for owned in root.glob("owned-*"):
        case = owned.name.removeprefix("owned-")
        # Look for the file first. A child seen alive afterwards has lost it.
        if not (root / owned.read_text()).exists():
            assert free(root / ("held-" + case)), "removed under a live child: " + case


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def git(root, folder, *args):
    subprocess.run(["/usr/bin/git", *args], cwd=folder, check=True, timeout=10, capture_output=True,
                   env=dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_CONFIG_GLOBAL="/dev/null",
                            GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                            GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="local@example.invalid",
                            GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="local@example.invalid"))


class Hub(Handler):
    def ready(self, case):
        """Hold a claim until the child before it is really gone."""
        root = self.server.root
        if case == "three":
            return free(root / "held-one")
        if case == "plan-two":
            return not homes(root) and free(root / "held-plan-one")
        if case == "room-two":
            return not (root / COPY).exists() and free(root / "held-room-one")
        return True

    def job(self, case):
        attempt = dict(id=case, bot="fixture", prompt=case, config=dict(runtime="antigravity"), lease_seconds=90)
        if case.startswith("plan-"):
            plan = dict(PLAN)
            encoding = "unified"
            if case.startswith("plan-warm"):
                attempt["thread_id"] = self.server.thread
                if case in ("plan-warm3", "plan-warm4", "plan-warm5"):
                    plan["revision"] += 1
                if case in ("plan-warm4", "plan-warm5"):
                    encoding = "legacy"
                if case == "plan-warm5":
                    plan["id"] = "other"
            attempt.update(subscriptions=[dict(plan, source="agent")], attempt_credential_required=True,
                           attempt_credential=dict(plan, billing="subscription", encoding=encoding))
        elif case.startswith("room-"):
            attempt.update(bot="assistant", personal=True, conversation=dict(
                id="chat", kind="chat", scope="personal", owner_actor="human:fixture"))
            attempt["config"]["session"] = "bot"
        else:
            attempt["thread_id"] = self.server.thread
        return attempt

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        aid, action = self.path.split("/")[-2:]
        if action == "claim" and hub.index == len(hub.done) and hub.index < len(hub.cases):
            case = hub.cases[hub.index]
            if not self.ready(case):
                return self.reply({})
            hub.index += 1
            (hub.root / "case").write_text(case)
            return self.reply(dict(attempt=self.job(case)))
        if action == "started":
            hub.starts.append(data)
        if action == "events":
            hub.events.append(data)
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if action == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if action == "complete":
            hub.done[aid] = data
            self.reply({})
            if len(hub.done) == len(hub.cases):
                hub.end.set()
            return
        self.reply({})


def settle(hub, runner):
    """Observe the children throughout the turns and the runner's own stop."""
    until = time.monotonic() + 30
    while not hub.end.wait(.02):
        assert runner.poll() is None and time.monotonic() < until, (
            f"Antigravity lifetime stalled at claim {hub.index}, done {len(hub.done)}")
        watch(hub.root)
    # Do not race supervisor shutdown against the normal TERM being tested.
    # Parked children still exercise shutdown with no extra grace.
    last = hub.cases[-1]
    if last in ("plan-two", "room-two"):
        while not (hub.root / ("term-" + last)).exists():
            assert runner.poll() is None and time.monotonic() < until, ("missing cleanup TERM", last)
            watch(hub.root)
            time.sleep(.01)
    runner.terminate()
    until = time.monotonic() + 12
    while runner.poll() is None:
        assert time.monotonic() < until, "stop did not return"
        watch(hub.root)
        time.sleep(.02)
    assert runner.returncode == 0, "supervisor stop"
    # No grace here. A returned stop means that every child has gone.
    for lease in hub.root.glob("held-*"):
        assert free(lease), "child outlived the stop: " + lease.name


def supervised(binary, *cases):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        root = Path(tmp).resolve()
        (root / "fake").mkdir()
        (root / "fake/antigravity.py").write_text(CHILD)
        hub.root, hub.cases, hub.thread = root, cases, str(uuid4())
        hub.index, hub.starts, hub.events, hub.done, hub.end = 0, [], [], {}, Event()
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="lifetime", token="synthetic",
                   projects_dir="projects", keep_warm=True, capacity=1, synthetic_keeper_idle_ms=3000)
        if cases[0].startswith("plan-"):
            cfg.update(synthetic_accounts=True, synthetic_plans=True, synthetic_attempt_plans=True)
        if cases[0].startswith("room-"):
            repo = root / "projects/bot-assistant"
            (repo / "memory").mkdir(parents=True)
            (repo / "memory/lesson.md").write_text("shared")
            git(root, repo, "init", "-q", "-b", "main")
            git(root, repo, "add", "--", "memory")
            git(root, repo, "commit", "-qm", "shared seed")
            cfg["repos"] = dict(assistant="projects/bot-assistant")
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            settle(hub, runner)
        finally:
            if runner.poll() is None:
                runner.kill()
                runner.wait()
            hub.shutdown()
        for row in hub.starts:
            validate_start(row)
        for batch in hub.events:
            validate_events(batch)
        assert "Fixture notice" not in json.dumps(hub.events), "plain provider text published"
        for case in cases:
            row = hub.done[case]
            validate_completion(row)
            if case == "partial":
                assert row["outcome"] == "failed" and row.get("limited") is True, "unfinished last line lost"
            else:
                assert row["outcome"] == "completed" and row["text"] == "answer", "outcome " + case
        CHECKS[cases[0]](root)
    print("PASS Antigravity lifetime", *cases)


def warm(root):
    # One child serves two turns. Released unused, it ignores EOF and TERM,
    # and the next turn resumes its conversation in a child of its own.
    one, two, three = rows(root / "prompts")
    assert one["pid"] == two["pid"] != three["pid"], "process reuse"
    assert rows(root / "sessions") == [dict(case="one", method="session/new"),
                                       dict(case="three", method="session/resume")], "conversation"


def plans(root):
    one, two = rows(root / "prompts")
    assert one["pid"] != two["pid"] and one["home"] != two["home"], "plan home reused after exit"
    for row in (one, two):
        assert row["home"].startswith("acp-plan-") and row["format"] == "unified"
        assert (root / ("term-" + row["case"])).read_text() == "present", "home removed before TERM"
    assert not homes(root) and not list((root / STATE).glob(".rattle-slot-*")), "plan home retained"


def kept_plans(root):
    first, same, changed, legacy, other = rows(root / "prompts")
    assert first["pid"] == same["pid"] and first["home"] == same["home"]
    assert first["inode"] == same["inode"]
    assert [r["format"] for r in (first, same, changed, legacy, other)] == ["unified"] * 3 + ["legacy"] * 2
    launches = (first, changed, legacy, other)
    assert len({row["pid"] for row in launches}) == len({row["home"] for row in launches}) == 4
    assert all(row["homes"] == 1 for row in (*launches, same)), "older process home not released"
    assert not homes(root) and not list((root / STATE).glob(".rattle-slot-*"))


def rooms(root):
    one, two = rows(root / "prompts")
    # The pin keeps one process and folder here. The engine does not park a
    # personal turn yet, so only the copy's path, content and end can match.
    assert one["pid"] != two["pid"], "personal turns are now warm: extend this case to one process"
    for row in (one, two):
        assert row["cwd"] == COPY and row["left"] == [False, False, False], "room copy " + row["case"]
        assert (root / ("term-" + row["case"])).read_text() == "present", "copy removed before TERM"
    assert not (root / COPY).exists(), "room copy retained"
    source = root / "projects/bot-assistant"
    assert (source / "memory/lesson.md").read_text() == "shared" and not (source / "litter.txt").exists()


def partial(root):
    assert not (root / "prompts").exists()


CHECKS = {"partial": partial, "one": warm, "plan-one": plans, "room-one": rooms, "plan-warm1": kept_plans}


def output(binary):
    with fake(binary, "antigravity") as host:
        host.send("turn", prompt="one")
        for line in ("", "  ", "Fixture notice", "", " \t ", '{"half":'):
            compare(host.send("in", line=line), [], "plain provider output")
        host.ack("initialize")
        compare(host.frames[-1]["method"], "authenticate", "answer after plain output")
        host.send("exit", code=7)
        failure, = [row for row in host.events if row["kind"] == "turn_failed"]
        assert failure["process_exit"] and failure["error"].endswith(': Fixture notice\n{"half":'), "exit detail"
    print("PASS Antigravity provider output")


def plan_host(binary):
    """The provider host keeps one plan home for as long as its process."""
    with fake(binary, "antigravity", home="state-plan", supervised=True, keep=True,
              synthetic_acp_plan=True, _acp_plan_encoding="unified") as host:
        state = host.folder / "state-plan"
        state.mkdir(mode=0o700)

        def current():
            args = host.args[-1]
            return host.folder / args[args.index("--gemini-dir") + 1]

        host.send("turn", prompt="one")
        first = current()
        assert (first / "fixture-format").read_text() == "unified"
        host.ack("initialize")
        host.ack("authenticate")
        host.ack("session/new", sessionId="active")
        host.ack("session/prompt", stopReason="end_turn")
        compare(host.send("park"), [], "keep the process")
        assert (first / "fixture-format").exists(), "home removed while its process is kept"
        host.send("turn", prompt="two")
        host.ack("session/prompt", stopReason="end_turn")
        compare(len(host.args), 1, "one process")
        compare(len([row for row in host.events if row["kind"] == "turn_completed"]), 2, "both turns")
        assert list(state.glob("acp-plan-*")) == [first], "second home for a kept process"
        # A stop request alone does not end the process or its home.
        host.send("close")
        compare(host.signals, ["TERM"], "stop request")
        assert (first / "fixture-format").exists(), "home removed before the exit receipt"
        host.send("exit", code=-9)
        host.send("turn", prompt="three")
        second = current()
        compare(len(host.args), 2, "replacement process")
        assert second != first and list(state.glob("acp-plan-*")) == [second], "replacement home"
        host.send("close")
        host.send("exit", code=-9)
        # Replacing the finished host releases the last home.
        host.send("open", provider="antigravity", thread_id=str(uuid4()), home="state-plan", cwd=str(host.folder))
        assert not list(state.glob("acp-plan-*")) and not list(state.glob(".rattle-slot-*")), "home retained"
    print("PASS Antigravity plan home in a kept host")


if __name__ == "__main__":
    program = str(Path(sys.argv[1]).resolve())
    output(program)
    plan_host(program)
    supervised(program, "partial")
    supervised(program, "one", "two", "three")
    supervised(program, "plan-one", "plan-two")
    supervised(program, *(f"plan-warm{i}" for i in range(1, 6)))
    supervised(program, "room-one", "room-two")
