"""Observe Codex auto-goals during release, parking and process takeover."""
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from replay import fake, compare
from threads import Handler, ROOT
from wire import validate_completion

FAKE = r'''
from pathlib import Path
import json, sys, time

folder = Path(__file__).parent

def emit(**data):
    print(json.dumps(data), flush=True)

def receive(method):
    request = json.loads(sys.stdin.readline())
    assert request["method"] == method
    return request

def wait(name):
    while not (folder / name).exists():
        time.sleep(.01)

def turn(name):
    request = receive("turn/start")
    assert request["params"]["input"][0]["text"] == name
    emit(id=request["id"], result=dict(turn=dict(id=name)))
    emit(method="turn/started", params=dict(threadId="shared", turn=dict(id=name)))
    if name == "first":
        emit(method="thread/goal/updated", params=dict(threadId="shared", goal=dict(status="active")))
    emit(method="turn/completed", params=dict(threadId="shared", turn=dict(id=name, status="completed")))

with (folder / "trace").open("a") as trace:
    print("started", file=trace)
emit(id=receive("initialize")["id"], result={})
receive("initialized")
emit(id=receive("thread/start")["id"], result=dict(thread=dict(id="shared")))
turn("first")
wait("first")
emit(method="turn/started", params=dict(threadId="shared", turn=dict(id="stray")))
pause = receive("thread/goal/set")
assert pause["params"] == dict(threadId="shared", status="paused")
(folder / "paused").touch()
wait("admitted")
emit(id=pause["id"], result=dict(goal=dict(status="paused")))
stop = receive("turn/interrupt")
assert stop["params"] == dict(threadId="shared", turnId="stray")
emit(id=stop["id"], result={})
turn("second")
sys.stdin.read()
'''


def release(binary, case):
    with fake(binary, "codex", keep=True) as host:
        host.send("turn", prompt="demo")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="shared"))
        host.ack("turn/start", turn=dict(id="first"))
        host.incoming(dict(method="turn/started", params=dict(threadId="shared", turn=dict(id="first"))))
        state = "paused" if case == "paused" else "active"
        host.incoming(dict(method="thread/goal/updated", params=dict(threadId="shared", goal=dict(status=state))))
        host.incoming(dict(method="turn/completed", params=dict(threadId="shared", turn=dict(id="first"))))
        update = dict(method="turn/started", params=dict(threadId="shared", turn=dict(id="stray")))
        if case == "before":
            host.incoming(update)
        before = len(host.events)
        host.send("park", elapsed_ms=1000)
        if case != "before":
            host.incoming(update)
        compare(host.incoming(update), [], "duplicate start")
        compare(host.incoming(dict(method="item/agentMessage/delta",
                                   params=dict(threadId="shared", turnId="stray", delta="ignore"))), [], "idle output")
        compare(len(host.events), before, "parked events")
        if case == "paused":
            compare(host.frames[-1]["method"], "turn/start", "already paused")
            return
        query = host.frames[-1]
        compare(query["method"], "thread/goal/set", "pause request")
        compare(query["params"], dict(threadId="shared", status="paused"), "pause thread")
        if case == "timeout":
            compare(host.send("tick", elapsed_ms=5999), [], "early pause timeout")
            host.send("tick", elapsed_ms=6000)
        elif case == "refusal":
            host.incoming(dict(id=query["id"], error=dict(message="fixture")))
        else:
            host.ack("thread/goal/set", goal=dict(status="paused"))
        compare(host.frames[-1]["method"], "turn/interrupt", "stop orphan")
        compare(host.frames[-1]["params"], dict(threadId="shared", turnId="stray"), "stop only orphan")
        compare(host.incoming(dict(id=query["id"], result={})), [], "duplicate pause receipt")
        host.send("turn", prompt="next")
        compare(host.frames[-1]["method"], "turn/start", "take without interrupt acknowledgment")
        compare(len(host.args), 1, "kept process")


class ParkHub(Handler):
    def do_POST(self):
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        if action == "claim":
            if hub.count == 2 or (hub.count == 1 and not (hub.folder / "paused").exists()):
                self.reply({})
                return
            case = ("first", "second")[hub.count]
            hub.count += 1
            self.reply(dict(attempt=dict(id=case, bot="fixture", thread_id="shared", lease_seconds=90,
                                         config=dict(runtime="codex"), prompt=case)))
        elif action == "events":
            self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        elif action == "started":
            if aid == "second":
                (hub.folder / "admitted").touch()
            self.reply({})
        elif action == "complete":
            hub.done[aid] = row
            self.reply({})
            (hub.folder / aid).touch()
            if aid == "second":
                hub.end.set()
        elif action == "heartbeat":
            self.reply(dict(turns_at_once=1))
        else:
            self.reply({})


def run(root, binary, hub):
    hub.folder = root / "fake"
    hub.folder.mkdir()
    (hub.folder / "codex.py").write_text(FAKE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="park", projects_dir="projects",
               token="synthetic", keep_warm=True, capacity=1)
    (root / "runner.json").write_text(json.dumps(cfg))
    p = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(25), f"parked handoff stopped at {hub.count}"
        p.terminate()
        assert p.wait(timeout=10) == 0
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
    assert (hub.folder / "trace").read_text().splitlines() == ["started"]
    for name in ("first", "second"):
        validate_completion(hub.done[name])
        assert hub.done[name]["outcome"] == "completed"
    print("PASS parked Codex pause before second prompt")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    for case in ("before", "after", "timeout", "refusal", "paused"):
        release(binary, case)
        print("PASS parked Codex", case)
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), ParkHub) as hub:
        hub.done, hub.count, hub.end = {}, 0, Event()
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), binary, hub)
        finally:
            hub.shutdown()
