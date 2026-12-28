"""Idle keeper boundaries and cold resumes of generated loopback children."""
import fcntl
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import uuid4

from threads import Handler, ROOT
from wire import validate_start, validate_events, validate_completion


def boundary(binary, config, limit):
    events = [
        dict(op="claim", aid="one", thread="shared"),
        dict(op="start", aid="one"),
        dict(op="finish", aid="one"),
        dict(op="tick", at_ms=limit - 1),
        dict(op="tick", at_ms=limit),
        dict(op="claim", aid="two", thread="shared"),
        dict(op="start", aid="two"),
    ]
    request = json.dumps(dict(events=events, **config)) + "\n"
    reply = subprocess.run([binary, "--lifecycle"], input=request, capture_output=True,
                           text=True, timeout=10, check=True)
    states = json.loads(reply.stdout)["states"]
    assert len(states) == len(events) and all(row["ok"] for row in states)
    assert states[3]["parked"][0]["owner"] == "one" and not states[3]["killed"]
    assert not states[4]["parked"] and states[4]["killed"] == [1]
    assert states[-1]["handle"] == 2


CHILD = r'''
import fcntl, json, sys
from pathlib import Path

root = Path(__file__).parent
lock = (root / "held").open("a")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
log = root / "prompts"
first = not log.exists()
name = "before" if first else "after"
thread = (root / "thread").read_text()

def send(**fields):
    print(json.dumps(fields), flush=True)

def read(method):
    row = json.loads(sys.stdin.readline())
    assert row["method"] == method
    return row

def received(text):
    assert text == name
    with log.open("a") as trace:
        print(text, file=trace)

if Path(__file__).stem == "claude":
    flag = "--session-id" if first else "--resume"
    assert sys.argv[sys.argv.index(flag) + 1] == thread
    prompt = json.loads(sys.stdin.readline())
    received(prompt["message"]["content"][0]["text"])
    send(type="system", subtype="init", session_id=thread)
    send(type="user", isReplay=True, uuid=prompt["uuid"])
    send(type="result", result=name)
else:
    send(id=read("initialize")["id"], result=dict(agentCapabilities=dict(sessionCapabilities=dict(resume={}))))
    send(id=read("authenticate")["id"], result={})
    session = read("session/new" if first else "session/resume")
    if not first:
        assert session["params"]["sessionId"] == "active"
    option = dict(id="model", type="select", currentValue="gemini-4-neon", options=[dict(value="gemini-4-neon")])
    send(id=session["id"], result=dict(sessionId="active", configOptions=[option]))
    prompt = read("session/prompt")
    received(prompt["params"]["prompt"][0]["text"])
    send(method="session/update", params=dict(sessionId="active", update=dict(
        sessionUpdate="agent_message_chunk", content=dict(type="text", text=name))))
    send(id=prompt["id"], result=dict(stopReason="end_turn"))
if sys.stdin.readline():
    (root / "extra").touch()
'''


def occupied(path):
    with path.open("r") as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


class Hub(Handler):
    def do_POST(self):
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if action == "claim" and len(hub.done) == hub.n and hub.n < 2:
            # A later claim must not itself cause the eviction.
            if hub.n and occupied(hub.folder / "held"):
                return self.reply({})
            name = ("before", "after")[hub.n]
            hub.n += 1
            return self.reply(dict(attempt=dict(id=name, bot="fixture", thread_id=hub.thread, prompt=name,
                                  config=dict(runtime=hub.runtime), lease_seconds=90, run_session=True,
                                  run_timings=True, run_timings_turn=True)))
        if action == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if action == "events":
            hub.events.append(row)
            return self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        if action == "started":
            hub.starts.append(row)
        if action == "complete":
            if aid == "before" and (hub.folder / "held").is_file():
                hub.held = occupied(hub.folder / "held")
            hub.done[aid] = row
        self.reply({})
        if len(hub.done) == 2 or any(v["outcome"] != "completed" for v in hub.done.values()):
            hub.end.set()


def replaced(binary, runtime):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Hub) as hub:
        root = Path(tmp)
        hub.starts, hub.events, hub.done = [], [], {}
        hub.end, hub.held, hub.n = Event(), False, 0
        hub.runtime, hub.thread, hub.folder = runtime, str(uuid4()), root / "fake"
        hub.folder.mkdir()
        (hub.folder / "thread").write_text(hub.thread)
        (hub.folder / (runtime + ".py")).write_text(CHILD)
        config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="expiry", capacity=1,
                      projects_dir="projects", keep_warm=True, synthetic_keeper_idle_ms=1000)
        (root / "runner.json").write_text(json.dumps(config))
        Thread(target=hub.serve_forever, daemon=True).start()
        child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(25), ("idle retirement", runtime, hub.n, len(hub.done))
        finally:
            child.terminate()
            try:
                assert child.wait(timeout=10) == 0
            finally:
                hub.shutdown()
        assert hub.held and len(hub.starts) == 2
        assert not (hub.folder / "extra").exists()
        assert (hub.folder / "prompts").read_text().splitlines() == ["before", "after"]
        for row in hub.starts:
            validate_start(row)
            assert row["thread_id"] == hub.thread
        for batch in hub.events:
            validate_events(batch)
        for name in ("before", "after"):
            done = hub.done[name]
            validate_completion(done)
            assert done["outcome"] == "completed" and done["text"] == name
            assert done["timings"]["warm"] is False
            assert done["session"]["kind"] == ("new" if name == "before" else "resumed")
        print("PASS idle replacement", runtime)


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    boundary(binary, {}, 120_000)
    for value in (0, 99, 120_001, "100"):
        boundary(binary, dict(synthetic_keeper_idle_ms=value), 120_000)
    boundary(binary, dict(synthetic_keeper_idle_ms=100), 100)
    for runtime in ("claude", "antigravity"):
        replaced(binary, runtime)
