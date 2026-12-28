"""Interrupt acknowledgement and safe Codex worker reuse on a disposable hub."""
from http.server import HTTPServer
from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from threads import Handler, ROOT
from wire import validate_completion, validate_events, validate_start

CHILD = r'''
from pathlib import Path
import json, os, sys

folder = Path(__file__).parent
lease = Path(os.environ["TICO_LEASE_FILE"])
mode = (folder / "mode").read_text()
log = folder / "actions"
second = log.exists()

def emit(**row):
    print(json.dumps(row), flush=True)

for line in sys.stdin:
    row = json.loads(line)
    op = row["method"]
    args = row.get("params", {})
    with log.open("a") as out:
        print(op, file=out)
    if op == "initialize":
        emit(id=row["id"], result={})
    elif op == "initialized":
        continue
    elif op in ("thread/start", "thread/resume"):
        assert op == ("thread/resume" if second else "thread/start")
        if second:
            assert args["threadId"] == "shared"
        emit(id=row["id"], result=dict(thread=dict(id="shared")))
    elif op == "turn/start":
        text = args["input"][0]["text"]
        name = "later" if second else "early"
        assert name in text and lease.read_text() == "fixture-" + name
        if second:
            assert "early" not in text
        emit(id=row["id"], result=dict(turn=dict(id=name)))
        emit(method="turn/started", params=dict(threadId="shared", turn=dict(id=name)))
        if second:
            emit(method="turn/completed", params=dict(threadId="shared", turn=dict(id=name, status="completed")))
    elif op == "turn/interrupt":
        assert args == dict(threadId="shared", turnId="early")
        emit(id=row["id"] + int(mode == "mismatch"), result={})
        emit(method="turn/completed", params=dict(threadId="shared", turn=dict(id="early", status="interrupted")))
        second = True
    else:
        raise AssertionError("unexpected command")
'''


class Control(Handler):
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
            hub.events.append(data)
            if aid == "early" and any(e["kind"] == "status" and e["payload"].get("state") == "active"
                                      for e in data["events"]):
                hub.active = True
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "renew":
            if aid == "early" and hub.active:
                hub.renewed = True
                if hub.mode == "loss":
                    return self.reply({}, status=403)
                return self.reply(dict(stop=True, stop_reason="fixture stop", lease_seconds=90))
            return self.reply(dict(lease_seconds=90))
        if op == "started":
            hub.starts.append(data)
            if aid == "later" and hub.initial:
                hub.blank.append(hub.initial.read_bytes() == b"")
        if op == "complete":
            if aid == "early":
                files = list(hub.leases.glob("*/lease-token"))
                if len(files) == 1:
                    hub.initial = files[0]
                    hub.blank.append(hub.initial.read_bytes() == b"")
            hub.done[aid] = data
        self.reply({})
        if len(hub.done) == 2 or any(row["outcome"] == "failed" for row in hub.done.values()):
            hub.end.set()


def run(binary, mode):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Control) as hub:
        root = Path(tmp)
        folder = root / "fake"
        folder.mkdir()
        (folder / "mode").write_text(mode)
        (folder / "codex.py").write_text(CHILD)
        hub.mode, hub.leases, hub.initial = mode, root / "state-check/warm", None
        hub.n, hub.end, hub.active, hub.renewed = 0, Event(), False, False
        hub.done, hub.starts, hub.events, hub.blank = {}, [], [], []
        settings = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="check", projects_dir="projects",
                        keep_warm=True, capacity=1, synthetic_renew_ms=100)
        (root / "runner.json").write_text(json.dumps(settings))
        Thread(target=hub.serve_forever, daemon=True).start()
        child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(35), ("interrupted", mode, hub.n, hub.active, hub.renewed, len(hub.done))
        finally:
            child.terminate()
            try:
                assert child.wait(timeout=10) == 0
            finally:
                hub.shutdown()
        assert hub.renewed and hub.blank == [True, True], ("blank until started", mode)
        assert len(hub.starts) == 2
        for row in hub.starts:
            validate_start(row)
            assert row["thread_id"] == "shared"
        for row in hub.done.values():
            validate_completion(row)
        for batch in hub.events:
            validate_events(batch)
        assert hub.done["early"]["outcome"] == "interrupted"
        assert hub.done["later"]["outcome"] == "completed"
        assert hub.done["later"]["timings"]["warm"] == (mode == "confirmed"), mode
        expected = ["initialize", "initialized", "thread/start", "turn/start", "turn/interrupt"]
        if mode != "confirmed":
            expected.extend(["initialize", "initialized", "thread/resume"])
        expected.append("turn/start")
        assert (folder / "actions").read_text().splitlines() == expected, mode
        print("PASS Codex interrupted", mode)


if __name__ == "__main__":
    for mode in ("confirmed", "mismatch", "loss"):
        run(Path(sys.argv[1]).resolve(), mode)
