"""Codex retry recovery and expiry with real fake children and logical time."""
from contextlib import contextmanager
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

from replay import Fake, check, compare, fake
from threads import Handler, ROOT
from wire import validate_completion, validate_events, validate_start

sys.path.insert(0, str(ROOT))
import supervisor

FIRST = 100
DEADLINE = FIRST + 600000
CHILD = r'''
from pathlib import Path
import json, os, signal, sys

folder = Path(__file__).parent
mode = (folder / "mode").read_text()
log = folder / "actions"
second = log.exists()
late = mode == "plain" and not second
listing = None

def emit(**row):
    print(json.dumps(row), flush=True)

def notify(method, **params):
    emit(method=method, params=dict(threadId="shared", **params))

def leave(*_):
    # An expired turn can still end while its process is being stopped.
    if late:
        row = dict(method="turn/completed", params=dict(threadId="shared", turn=dict(status="completed")))
        os.write(1, (json.dumps(row) + "\n").encode())
    os._exit(0)

signal.signal(signal.SIGTERM, leave)
for line in sys.stdin:
    row = json.loads(line)
    op, args = row["method"], row.get("params", {})
    with log.open("a") as out:
        print(op, file=out)
    if op == "initialize":
        emit(id=row["id"], result={})
    elif op == "initialized":
        continue
    elif op in ("thread/start", "thread/resume"):
        assert op == ("thread/resume" if second else "thread/start")
        emit(id=row["id"], result=dict(thread=dict(id="shared")))
    elif op == "turn/start":
        name = "later" if second else "early"
        emit(id=row["id"], result=dict(turn=dict(id=name)))
        notify("turn/started", turn=dict(id=name))
        if second:
            notify("turn/completed", turn=dict(id=name, status="completed"))
            continue
        if mode == "held":
            notify("item/started", turnId=name, item=dict(type="commandExecution", id="open", command="demo"))
        notify("error", turnId=name, willRetry=True, error=dict(message="Reconnecting... 1/5"))
        if mode == "hub":
            notify("item/agentMessage/delta", turnId=name, delta="back")
            notify("turn/completed", turn=dict(id=name, status="completed"))
            second = True
    elif op == "turn/steer":
        emit(id=row["id"], result=dict(turnId="early"))
        if args["input"][0]["text"] == "recover":
            notify("item/agentMessage/delta", turnId="early", delta="back")
        else:
            notify("turn/completed", turn=dict(id="early", status="completed"))
            second = True
    elif op == "thread/backgroundTerminals/list":
        listing = row["id"]
    elif op == "turn/interrupt":
        assert args == dict(threadId="shared", turnId="early")
        if mode == "held":
            emit(id=row["id"], result={})
            notify("turn/completed", turn=dict(id="early", status="interrupted"))
            emit(id=listing, result=dict(data=[]))
    else:
        raise AssertionError("unexpected command")
leave()
'''


def endings(host):
    return [e for e in host.events if e["kind"] in ("turn_failed", "turn_completed")]


class Managed(Fake):
    """Carry the runner's actions to a supervised child. Only time is simulated."""

    def __init__(self, child, processes):
        super().__init__(child, "codex")
        self.processes = processes
        self.clock = 0
        self.received = []
        self.exits = 0

    def send(self, op, **fields):
        result = super().send(op, **fields)
        for action in result:
            if action["op"] in ("spawn", "out", "close", "signal"):
                reply = self.processes.action(dict(action, id="retry"))
                check("error" not in reply, "supervised action")
        return result

    def until(self, ready, label):
        limit = time.monotonic() + 15
        while not ready():
            check(time.monotonic() < limit, label)
            for row in self.processes.action(dict(op="poll", ms=1000))["events"]:
                if row["op"] == "in":
                    frame = json.loads(row["line"])
                    self.received.append(frame.get("method"))
                    self.send("in", elapsed_ms=self.clock, frame=frame)
                elif row["op"] == "exit":
                    self.exits += 1
                    self.send("exit", code=row["code"], stderr=row["stderr"])

    def tick(self, elapsed):
        self.clock = elapsed
        return self.send("tick", elapsed_ms=elapsed)


@contextmanager
def managed(program, mode):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        root = Path(tmp).resolve()
        (root / "fake").mkdir()
        (root / "fake/mode").write_text(mode)
        (root / "fake/codex.py").write_text(CHILD)
        processes = supervisor.Processes(root)
        child = subprocess.Popen([program, "--provider"], cwd=root, env=processes.env, encoding="utf-8",
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            host = Managed(child, processes)
            host.actions = root / "fake/actions"
            host.send("open", provider="codex", thread_id="reserved")
            host.send("turn", prompt="early")
            host.clock = FIRST
            host.until(lambda: any(e["kind"] == "error" for e in host.events), "retry notice")
            compare(host.tick(DEADLINE - 1), [], "early timeout")
            yield host
            exits = host.exits
            host.send("close")
            host.until(lambda: host.exits > exits, "final exit")
            child.stdin.close()
            check(child.wait(timeout=5) == 0, "provider process exit")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            child.stdin.close()
            child.stdout.close()
            for proc in list(processes.live.values()):
                supervisor.stop(proc)
            processes.writer.close()


def later(host, launches):
    host.clock = 0
    count = len(endings(host))
    host.send("turn", prompt="later")
    host.until(lambda: len(endings(host)) > count, "later turn")
    compare(len(endings(host)), count + 1, "later ending count")
    compare((endings(host)[-1]["kind"], endings(host)[-1]["turn_id"]), ("turn_completed", "later"), "later ending")
    compare(len(host.args), launches, "process launches")


def recovered(program):
    with managed(program, "recover") as host:
        host.send("steer", prompt="recover", uuid="one")
        host.until(lambda: any(e["kind"] == "delta" for e in host.events), "model progress")
        for elapsed in (DEADLINE, DEADLINE + 700000):
            compare(host.tick(elapsed), [], "recovered before deadline")
        host.send("steer", prompt="finish", uuid="two")
        host.until(lambda: endings(host), "recovered ending")
        compare([e["kind"] for e in endings(host)], ["turn_completed"], "one recovered ending")
        compare((host.signals, host.closed), ([], 0), "recovered process kept")
        check("turn/interrupt" not in [f["method"] for f in host.frames], "recovered turn interrupted")
        later(host, 1)


def expired(program, mode):
    with managed(program, mode) as host:
        host.tick(DEADLINE)
        if mode == "held":
            compare([f["method"] for f in host.frames[-2:]],
                    ["thread/backgroundTerminals/list", "turn/interrupt"], "list and interrupt")
            compare((endings(host), host.signals), ([], []), "commands settle first")
            host.until(lambda: endings(host), "settled expiry")
            tool = host.events[-2]
            compare((tool["kind"], tool["item_id"], tool["status"]), ("tool", "open", "interrupted"), "open command")
        else:
            compare(host.frames[-1]["method"], "turn/interrupt", "expired turn interrupted")
        compare(len(endings(host)), 1, "one expiry")
        failed = endings(host)[0]
        compare((failed["kind"], failed["turn_id"]), ("turn_failed", "early"), "expired turn")
        check("Reconnecting... 1/5" in failed["error"] and "10 minutes" in failed["error"], "expiry reason")
        compare((host.signals, host.closed), (["TERM"], 1), "one release")
        # The old process may still own the turn, so another cannot start on it.
        host.send("turn", prompt="blocked", expect_refusal=True)
        compare(len(host.args), 1, "no launch before exit")
        host.until(lambda: host.exits == 1, "expired process exit")
        check("turn/completed" in host.received, "late native ending")
        compare(host.tick(DEADLINE + 700000), [], "repeated deadline")
        compare(len(endings(host)), 1, "ending repeated after expiry")
        later(host, 2)
        compare(host.actions.read_text().splitlines()[-4:],
                ["initialize", "initialized", "thread/resume", "turn/start"], "fresh process resumes")


def late(program):
    """A native goal check and untagged frames cannot reopen an expired turn."""
    with fake(program, "codex") as host:
        host.send("turn", prompt="demo", goal=dict(action="continue", expected="objective"))
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="demo"))
        host.ack("turn/start", turn=dict(id="first"))

        def notice(method, elapsed=0, **params):
            return host.send("in", elapsed_ms=elapsed, frame=dict(method=method, params=dict(threadId="demo", **params)))

        notice("turn/started", turn=dict(id="first"))
        notice("error", FIRST, turnId="first", willRetry=True, error=dict(message="Reconnecting"))
        notice("thread/goal/cleared", 500000)
        query = host.frames[-1]
        compare(query["method"], "thread/goal/get", "pending goal check")
        host.send("tick", elapsed_ms=DEADLINE)
        compare([e["kind"] for e in endings(host)], ["turn_failed"], "one expiry")
        compare(host.send("tick", elapsed_ms=620000), [], "goal check after expiry")
        compare(host.incoming(dict(id=query["id"], error=dict(message="late"))), [], "late goal answer")
        compare(notice("turn/completed", turn=dict(status="completed")), [], "untagged ending")
        compare(notice("turn/completed", turn=dict(id="first", status="interrupted")), [], "native ending")
        compare(notice("turn/started", turn=dict(id="next")), [], "goal turn after expiry")
        compare(host.send("exit", code=-15), [], "exit after expiry")
        compare(host.signals, ["TERM"], "one termination")


def unsettled(program, case):
    """A failed command list still releases the expired turn exactly once."""
    with fake(program, "codex") as host:
        host.send("turn", prompt="demo")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="demo"))
        host.ack("turn/start", turn=dict(id="first"))
        scope = dict(threadId="demo", turnId="first")
        host.incoming(dict(method="item/started", params=dict(
            scope, item=dict(type="commandExecution", id="open", command="demo"))))
        host.send("in", elapsed_ms=FIRST, frame=dict(method="error", params=dict(
            scope, willRetry=True, error=dict(message="Reconnecting"))))
        host.send("tick", elapsed_ms=DEADLINE)
        listing, interrupt = host.frames[-2:]
        compare((listing["method"], interrupt["method"]),
                ("thread/backgroundTerminals/list", "turn/interrupt"), "settlement requests")
        compare(host.incoming(dict(id=interrupt["id"], result={})), [], "interrupt answer")
        compare(host.send("tick", elapsed_ms=DEADLINE + 9999), [], "settlement still pending")
        if case == "refused":
            host.incoming(dict(id=listing["id"], error=dict(message="not supported")))
        elif case == "timeout":
            host.send("tick", elapsed_ms=DEADLINE + 10000)
        else:
            host.send("exit", code=0)
        compare([e["kind"] for e in endings(host)], ["turn_failed"], "one unsettled expiry")
        check("10 minutes" in endings(host)[0]["error"], "expiry kept over exit")
        compare(host.signals, [] if case == "exit" else ["TERM"], "release after settlement")
        compare(host.incoming(dict(id=listing["id"], result=dict(data=[]))), [], "late list")
        compare(host.send("tick", elapsed_ms=DEADLINE + 20000), [], "repeated settlement")


class Recovery(Handler):
    def do_POST(self):
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if op == "claim" and hub.n < 2 and hub.n == len(hub.done):
            name = ("early", "later")[hub.n]
            hub.n += 1
            return self.reply(dict(attempt=dict(id=name, bot="demo", thread_id="shared", prompt=name,
                              config=dict(runtime="codex", model="sample"), lease_seconds=90, synthetic_lease=True,
                              run_timings=True, run_timings_turn=True)))
        if op == "events":
            hub.events.append((aid, data))
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "renew":
            return self.reply(dict(lease_seconds=90))
        if op == "started":
            hub.starts.append(data)
        if op == "complete":
            hub.done.append((aid, data))
        self.reply({})
        if len(hub.done) == 2:
            hub.end.set()


def hub_recovery(program):
    """The complete runner reports a recovered retry once and keeps its worker."""
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            HTTPServer(("127.0.0.1", 0), Recovery) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/mode").write_text("hub")
        (root / "fake/codex.py").write_text(CHILD)
        hub.n, hub.end, hub.done, hub.starts, hub.events = 0, Event(), [], [], []
        (root / "runner.json").write_text(json.dumps(dict(
            url=f"http://127.0.0.1:{hub.server_port}", runner_id="check", projects_dir="projects",
            keep_warm=True, capacity=1)))
        Thread(target=hub.serve_forever, daemon=True).start()
        child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", program, "run"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            check(hub.end.wait(35), "managed recovery")
        finally:
            child.terminate()
            try:
                check(child.wait(timeout=10) == 0, "runner exit")
            finally:
                hub.shutdown()
        for row in hub.starts:
            validate_start(row)
        for _, batch in hub.events:
            validate_events(batch)
        for _, row in hub.done:
            validate_completion(row)
        compare([(aid, row["outcome"]) for aid, row in hub.done],
                [("early", "completed"), ("later", "completed")], "one completion per attempt")
        errors = [e["payload"]["error"] for aid, batch in hub.events if aid == "early"
                  for e in batch["events"] if e["kind"] == "error"]
        compare(errors, ["Reconnecting... 1/5"], "one retry notice")
        check(hub.done[1][1]["timings"]["warm"], "recovered worker reused")
        compare((root / "fake/actions").read_text().splitlines(),
                ["initialize", "initialized", "thread/start", "turn/start", "turn/start"], "one Codex process")


if __name__ == "__main__":
    program = Path(sys.argv[1]).resolve()
    for name, run, *args in (
        ("recovered before deadline", recovered),
        ("expired once", expired, "plain"),
        ("expired with an open command", expired, "held"),
        ("late frames", late),
        ("command list refused", unsettled, "refused"),
        ("command list timeout", unsettled, "timeout"),
        ("exit while settling", unsettled, "exit"),
        ("hub recovery", hub_recovery),
    ):
        run(program, *args)
        print("PASS Codex retry", name)
