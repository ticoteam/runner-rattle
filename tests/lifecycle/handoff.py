"""Keep or replace a managed fake Codex around lease loss and a delayed exit receipt."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import supervisor

# The worker and a helper in its own session share one advisory lock. The next
# worker for the same bot can take it only when both have gone.
CHILD = r'''
import fcntl, json, os, signal, sys, time
from pathlib import Path

folder = Path(__file__).parent
bot = os.environ["HUB_BOT"]
label = Path(os.environ["TICO_LEASE_FILE"])
closes = (folder / "closes").exists()
signal.signal(signal.SIGTERM, signal.SIG_IGN)
held = (folder / (bot + ".held")).open("a")
fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

read, ready = os.pipe()
helper = os.fork()
if helper == 0:
    os.setsid()
    for fd in (0, 1, 2, read):
        os.close(fd)
    os.write(ready, b"1")
    os.close(ready)
    while True:
        signal.pause()
os.close(ready)
assert os.read(read, 1) == b"1"
os.close(read)

def note(kind, *values):
    with (folder / "trace").open("a") as trace:
        print(json.dumps([bot, kind, os.getpid(), *values]), file=trace)

def emit(**row):
    print(json.dumps(row), flush=True)

note("start", helper)
thread = ""
for line in sys.stdin:
    row = json.loads(line)
    op, args = row["method"], row.get("params", {})
    if op == "initialize":
        emit(id=row["id"], result={})
    elif op == "initialized":
        continue
    elif op in ("thread/start", "thread/resume"):
        thread = bot + "-session"
        assert op == "thread/start" or args["threadId"] == thread
        note("thread", op)
        emit(id=row["id"], result=dict(thread=dict(id=thread)))
    elif op == "turn/start":
        name = args["input"][0]["text"].split()[-1]
        assert args["threadId"] == thread and label.read_text() == "fixture-" + name
        note("prompt", name)
        emit(id=row["id"], result=dict(turn=dict(id=name)))
        emit(method="turn/started", params=dict(threadId=thread, turn=dict(id=name)))
        if closes and name == "first":
            os.close(1)
            continue
        while not (folder / (name + ".go")).exists():
            time.sleep(.01)
        # Nothing an earlier attempt did meanwhile can change this label.
        assert label.read_text() == "fixture-" + name
        emit(method="turn/completed", params=dict(threadId=thread, turn=dict(id=name, status="completed")))
    else:
        assert closes and op == "turn/interrupt"
        note("interrupt", args["turnId"])
note("eof", label.read_text())
while True:
    signal.pause()
'''


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value, status=200):
        content = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "claim":
            return self.reply(state.claim())
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=3))
        if op == "renew":
            return self.reply(*state.renew(aid))
        if op == "started":
            state.starts.append((aid, state.released))
        if op == "events":
            for event in data["events"]:
                if aid == "first" and event["kind"] == "diagnostic" and "Timed out" in event["payload"].get("text", ""):
                    state.cleanup[event["seq"]] = event["payload"]
            if any(e["kind"] == "status" and e["payload"].get("state") == "active" for e in data["events"]):
                state.active.add(aid)
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "inputs":
            return self.reply(dict(messages=[]))
        if op == "complete":
            return self.reply({}, state.complete(aid, data))
        self.reply({})


class State:
    """One HTTP request at a time reaches these methods."""

    def __init__(self, case, root):
        self.case, self.root, self.folder = case, root, root / "fake"
        self.names = ["other", "first", "second"] + (["third"] if case == "handoff" else [])
        self.claimed, self.starts, self.active, self.done = [], [], set(), {}
        self.refused, self.lost, self.since_loss, self.waits, self.last = 0, False, 0, 0, 0
        self.delayed = self.released = self.finished = False
        self.cleanup = {}
        self.launches, self.signals = [], []
        self.deadline = time.monotonic() + 30

    def go(self, name):
        (self.folder / (name + ".go")).touch()

    def trace(self):
        return [json.loads(line) for line in (self.folder / "trace").read_text().splitlines()]

    def label(self):
        return (self.root / "state-handoff/warm/turn-first/lease-token").read_text()

    def claim(self):
        name = self.names[len(self.claimed)] if len(self.claimed) < len(self.names) else ""
        ready = dict(other=True, first="other" in self.active,
                     second=self.refused > 0 if self.case == "handoff" else "first" in self.done,
                     # The same renewal worker has carried on well past the refusal.
                     third="second" in self.done and self.lost and self.since_loss >= 3)
        if not ready.get(name):
            return {}
        self.claimed.append(name)
        bot = "other" if name == "other" else "main"
        attempt = dict(id=name, bot=bot, thread_id=bot + "-kept", prompt=name, lease_seconds=60,
                       config=dict(runtime="codex"), synthetic_lease=True, run_timings=True, run_timings_turn=True)
        if name == "second" and self.case == "changed":
            attempt["fixture_environment"] = dict(TICO_FIXTURE_FRESH="changed")
        return dict(attempt=attempt)

    def renew(self, aid):
        if aid == "first":
            if self.case == "handoff" and "second" in self.done or self.case == "lost" and aid in self.active:
                self.lost = True
                return {}, 403
            if self.case == "closed" and aid in self.active:
                return dict(stop=True, stop_reason="fixture stop", lease_seconds=60), 200
        if aid == "other" and self.lost:
            self.since_loss += 1
            if self.case == "lost" and self.since_loss >= 3:
                self.go("first")
        if aid == "second" and self.delayed and not self.released:
            self.waits += 1
            if self.waits >= 2:
                self.go("other")
        if aid == "third" and "first" in self.done:
            # The first attempt has now been dropped while the third one runs.
            self.last += 1
            if self.last >= 3:
                self.go("third")
        return dict(lease_seconds=60), 200

    def complete(self, aid, data):
        if aid == "first" and self.case == "handoff" and "third" not in self.active:
            if not self.refused:
                assert self.label() == "", "parked worker kept a label"
            self.refused += 1
            return 503
        self.done[aid] = data
        if aid == "third":
            self.go("other")
        self.finished = len(self.done) == len(self.names)
        return 200


class DelayedExit(supervisor.Processes):
    old = held = None

    def action(self, req):
        s = state
        assert time.monotonic() < s.deadline, (s.case, s.claimed, s.starts, list(s.done), s.waits, s.since_loss)
        key = req.get("id", "")
        if req["op"] == "spawn" and key.startswith("turn-"):
            s.launches.append((key, s.released))
        if req["op"] == "signal" and key == "turn-first" and not s.finished:
            s.signals.append(req["signal"])
        if s.finished:
            self.stopping = True
        answer = super().action(req)
        if req["op"] == "spawn" and key == "turn-first":
            self.old = self.live[key]
        if req["op"] == "poll" and not s.finished:
            events = answer["events"]
            for item in events.copy():
                if item["id"] == "turn-first" and item["op"] == "exit":
                    self.gone()
                    self.held = item
                    events.remove(item)
                    s.delayed = True
            if self.held:
                if "other" in s.done and s.waits >= 2:
                    events.append(self.held)
                    self.held = None
                    s.released = True
                else:
                    answer["live"] += 1
        return answer

    def gone(self):
        # The receipt follows the reaper's exit, so the worker and its helper
        # have both been collected and the label was cleared beforehand.
        assert self.old.returncode is not None
        # A lost lease or an already parked result no longer waits here.
        # For a closed host we hold the exit past the cleanup deadline.
        assert ("first" in state.done) == (state.case != "closed"), state.case
        _, _, worker, helper = next(row for row in state.trace() if row[:2] == ["main", "start"])
        for pid in (self.old.pid, worker, helper):
            assert not Path("/proc", str(pid)).exists(), (state.case, "process outlived its receipt")
        assert state.label() == "", (state.case, "label outlived the worker")


def verify(s):
    rows = [row[1:] for row in s.trace() if row[0] == "main"]
    pids = [row[1] for row in rows if row[0] == "start"]
    prompts = [row[1:] for row in rows if row[0] == "prompt"]
    threads = [row[2] for row in rows if row[0] == "thread"]
    outcomes = {name: row["outcome"] for name, row in s.done.items()}
    assert outcomes == {name: "interrupted" if (s.case, name) == ("closed", "first") else "completed"
                        for name in s.names}, (s.case, outcomes)
    warm = {name: s.done[name]["timings"]["warm"] for name in s.names[2:]}
    if s.case == "handoff":
        # One process served all three turns, and the late loss stopped nothing.
        assert s.lost and s.refused and not s.delayed and not s.signals, (s.refused, s.signals)
        assert s.launches == [("turn-other", False), ("turn-first", False)], s.launches
        assert len(pids) == 1 and prompts == [[pids[0], name] for name in s.names[1:]], rows
        assert threads == ["thread/start"] and warm == dict(second=True, third=True), (threads, warm)
        return
    assert s.delayed and s.released and s.waits >= 2 and "KILL" in s.signals, (s.case, s.waits, s.signals)
    expected = [("other", False), ("first", False), ("second", True)]
    assert s.starts == expected, (s.case, s.starts)
    assert s.launches == [("turn-" + name, ready) for name, ready in expected], (s.case, s.launches)
    assert len(pids) == 2 and pids[0] != pids[1], (s.case, rows)
    assert prompts == [[pids[0], "first"], [pids[1], "second"]], (s.case, prompts)
    assert threads == ["thread/start", "thread/resume"] and warm == dict(second=False), (s.case, threads, warm)
    if s.case != "changed":
        # A worker that is not kept sees its cleared label before it is killed.
        assert ["eof", pids[0], ""] in rows, (s.case, rows)
    if s.case == "closed":
        assert ["interrupt", pids[0], "first"] in rows, rows
        assert len(s.cleanup) == 1 and "leftover_processes" not in next(iter(s.cleanup.values())), s.cleanup
    assert s.lost == (s.case == "lost")


supervisor.Processes = DelayedExit
binary = str(Path(sys.argv[1]).resolve())
for case in ("handoff", "lost", "changed", "closed"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-handoff-", dir="/tmp") as tmp:
        state = State(case, Path(tmp))
        state.folder.mkdir()
        (state.folder / "codex.py").write_text(CHILD)
        if case == "closed":
            (state.folder / "closes").touch()
        # Only the turns a case holds wait for the hub.
        for name in dict(handoff=("first", "second"), lost=("second",)).get(case, ("first", "second")):
            state.go(name)
        with HTTPServer(("127.0.0.1", 0), Hub) as hub:
            (state.root / "runner.json").write_text(json.dumps(dict(
                url=f"http://127.0.0.1:{hub.server_port}", runner_id="handoff", projects_dir="projects",
                keep_warm=True, capacity=3, synthetic_renew_ms=75)))
            worker = threading.Thread(target=hub.serve_forever, daemon=True)
            worker.start()
            sys.argv = [sys.argv[0], "--root", tmp, "--binary", binary, "run"]
            try:
                assert supervisor.main() == 0 and state.finished, (case, list(state.done))
            finally:
                hub.shutdown()
                worker.join(timeout=5)
        verify(state)
    print("Codex worker", "kept through an earlier attempt's lease loss" if case == "handoff"
          else "replaced only after confirmed exit: " + case)
