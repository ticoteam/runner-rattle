"""Synthetic Pi child ownership and private home lifetime.

Emit only case names and fixed assertions. Every process, lock and file is
created below one disposable root.
"""
import fcntl
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from threads import ROOT, Handler
from wire import validate_completion

STATE = "state-lifetime"
CHILD = r'''
from pathlib import Path
import fcntl, json, os, signal, sys

root = Path(os.environ["HOME"])
agent = root / os.environ["TICO_FIXTURE_PI_DIR"]
gate = agent / "relay.json"
nested = agent / "sessions" / "nested" / "note.json"
with (root / "starts").open("a") as log:
    print(agent.name, file=log)

def emit(**frame):
    print(json.dumps(frame), flush=True)

def observe(name):
    # TERM may arrive during the EOF write. Publish whole files only.
    pending = root / (name + ".pending")
    pending.write_text("present" if gate.exists() else "absent")
    os.replace(pending, root / name)

def term(*_):
    observe("at-term")
    os._exit(0)

def litter():
    # Pi keeps files of its own beside the ones the runner wrote.
    nested.parent.mkdir(parents=True)
    nested.write_text("{}")
    (agent / "outside").symlink_to(root / "kept", target_is_directory=True)

def descend(name):
    # A tool in its own session, holding no provider pipe, ignores TERM.
    read, write = os.pipe()
    if os.fork() == 0:
        os.setsid()
        os.close(read)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        lease = open(root / name, "w")
        fcntl.flock(lease, fcntl.LOCK_EX)
        for fd in range(3):
            os.close(fd)
        os.write(write, b"1")
        os.close(write)
        while True:
            signal.pause()
    os.close(write)
    assert os.read(read, 1) == b"1"
    os.close(read)

for line in sys.stdin:
    req = json.loads(line)
    if req["type"] == "steer":
        # Refuse the input. The runner cannot tell whether it was used.
        emit(type="response", id=req["id"], command="steer", success=False)
        continue
    assert req["type"] == "prompt"
    case = req["message"]
    emit(type="session", id="fixture-thread")
    if case in ("first", "fresh"):
        assert not nested.exists()
        litter()
        descend("held-" + case)
    elif case == "second":
        assert nested.read_text() == "{}"
    elif case == "crash":
        assert nested.exists()
        os._exit(7)
    elif case == "steer":
        assert json.loads(gate.read_text())["label"]
        signal.signal(signal.SIGTERM, term)
        (root / "steerable").touch()
        continue
    emit(type="message_end", message=dict(role="assistant", content="answer"))
    emit(type="agent_settled")
if (root / "steerable").exists():
    observe("at-eof")
    while True:
        signal.pause()
'''


def homes(root):
    return list((root / STATE).glob("pi-agent-*"))


def free(path):
    with path.open() as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


class Hub(Handler):
    def ready(self, case):
        """Hold the next claim until the previous child is really gone."""
        hub = self.server
        if case == "first":
            if homes(hub.root):
                return False
            script = hub.root / "fake/pi.py"
            script.unlink()
            script.write_text(CHILD)
        if case == "fresh":
            return not homes(hub.root) and free(hub.root / "held-first")
        return True

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        aid, action = self.path.split("/")[-2:]
        if action == "claim" and hub.index == len(hub.done) and hub.index < len(hub.cases):
            case = hub.cases[hub.index]
            if not self.ready(case):
                return self.reply({})
            hub.index += 1
            config = dict(runtime="pi", model="kimi-k3", synthetic_pi_agent=True)
            attempt = dict(id=case, bot="fixture", thread_id="fixture-thread", prompt=case,
                           config=config, lease_seconds=90)
            if case == "steer":
                config["model"] = "tico-medium-1.1"
                attempt["integrations"] = dict(gateway=True)
            return self.reply(dict(attempt=attempt))
        if action == "inputs" and aid == "steer" and (hub.root / "steerable").exists():
            return self.reply(dict(messages=[dict(id="note", body="note", from_actor="human:fixture")]))
        if action == "events":
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if action == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if action == "complete":
            if aid == "crash":
                # The exit receipt precedes the result, and releases both.
                hub.released = not homes(hub.root) and free(hub.root / "held-first")
            if aid == "refused":
                hub.unallocated = not homes(hub.root)
            hub.done[aid] = data
            self.reply({})
            if len(hub.done) == len(hub.cases):
                hub.end.set()
            return
        self.reply({})


def run(binary, cases):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        root = Path(tmp).resolve()
        (root / "fake").mkdir()
        (root / "kept").mkdir()
        (root / "kept/value").write_text("untouched")
        script = root / "fake/pi.py"
        if cases[0] == "refused":
            # The supervisor rejects a program outside its root before it
            # launches anything. The target is never opened or executed.
            script.symlink_to("/tmp/runner-rattle-absent/pi.py")
        else:
            script.write_text(CHILD)
        hub.root, hub.cases, hub.index, hub.done, hub.end = root, cases, 0, {}, Event()
        hub.released = False
        Thread(target=hub.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{hub.server_port}"
        cfg = dict(url=url, runner_id="lifetime", token="synthetic", keep_warm=True, capacity=1,
                   projects_dir="projects", synthetic_pi_relay=True,
                   synthetic_integrations=dict(gateway=url + "/v1/gateway", isolated=True))
        (root / "runner.json").write_text(json.dumps(cfg))
        child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(25), f"Pi lifetime stalled at claim {hub.index}, done {len(hub.done)}"
            child.terminate()
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            hub.shutdown()
        for case in cases:
            row = hub.done[case]
            validate_completion(row)
            failed = case in ("refused", "crash", "steer")
            assert row["outcome"] == ("failed" if failed else "completed"), "outcome " + case
            if not failed:
                assert row["text"] == "answer"
        starts = (root / "starts").read_text().splitlines()
        if cases[0] == "refused":
            # One child serves first, second and crash. The refused spawn
            # started none, and the replacement gets a home of its own.
            assert len(starts) == 2, "launches"
            assert hub.unallocated, "refused spawn retained home until after delivery"
            assert starts[0] != starts[1], "home reused after exit"
            assert hub.released, "crash result preceded home or descendant cleanup"
            assert free(root / "held-fresh"), "parked descendant outlived the runner"
        else:
            assert len(starts) == 1, "launches"
            assert hub.done["steer"]["undelivered"] == ["note"]
            assert (root / "at-term").read_text() == "absent", "label readable at TERM"
            seen = root / "at-eof"
            # TERM can interrupt the child before it reads the closed pipe.
            assert not seen.exists() or seen.read_text() == "absent", "label readable at EOF"
        assert not homes(root), "private home retained"
        assert (root / "kept/value").read_text() == "untouched", "cleanup followed a child link"
        print("PASS Pi process and home lifetime", *cases)


if __name__ == "__main__":
    for group in (("refused", "first", "second", "crash", "fresh"), ("steer",)):
        run(str(Path(sys.argv[1]).resolve()), group)
