"""Recovery of disposable Antigravity conversations under a local UUID."""
from contextlib import closing
from http.server import HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import uuid4

from threads import Handler, ROOT
from wire import validate_completion, validate_events, validate_start

CASES = ("missing", "localagain", "move", "again", "strict", "failed", "owed", "late", "network", "race")
REUSE = {"localagain": "missing", "again": "move", "owed": "failed"}
FAKE = r'''
import json, os, sys
from pathlib import Path

case = os.environ["TICO_FIXTURE_CASE"]
folder = Path(__file__).parent
def record(label):
    with (folder / case).open("a") as log:
        log.write(label + "\n")

def read(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    record(method)
    return frame

def emit(**frame):
    print(json.dumps(frame), flush=True)

def finish():
    sys.stdin.read()
    sys.exit(0)

record("launch")
emit(id=read("initialize")["id"], result=dict(agentCapabilities=dict(sessionCapabilities=dict(resume={}))))
emit(id=read("authenticate")["id"], result={})
renew = case in ("missing", "move", "failed", "race")
remote = "second" if case in ("again", "localagain", "owed") or renew else "first"
if case != "missing":
    resume = read("session/resume")
    assert resume["params"]["sessionId"] == ("first" if renew else remote)
    if renew or case in ("strict", "network"):
        reason = "network unavailable" if case == "network" else "Conversation not found"
        emit(id=resume["id"], error=dict(message=reason))
        if case in ("strict", "network"):
            finish()
    else:
        emit(id=resume["id"], result=dict(sessionId=remote))
if renew:
    create = read("session/new")
    if case == "race":
        # The child works inside its project. The runner's state directory
        # is relative to the disposable supervisor root.
        home = folder.parent / "state-acp"
        name = (folder / "race-id").read_text()
        target = home / "acp-threads" / (name + ".json")
        target.write_text(json.dumps(dict(conversation_id="winner")))
    emit(id=create["id"], result=dict(sessionId=remote))
request = read("session/prompt")
assert request["params"]["sessionId"] == remote
text = request["params"]["prompt"][0]["text"]
replay = renew or case == "owed"
assert ("latest messages before the current one are replayed here" in text) == replay
assert ("earlier-history" in text) == replay
assert "audience-limited" not in text
assert "body-" + case in text and text.endswith("header-" + case)
record("checked")
if case == "late":
    emit(id=request["id"], error=dict(message="Session not found"))
    finish()
emit(method="session/update", params=dict(sessionId=remote, update=dict(
    sessionUpdate="agent_message_chunk", content=dict(type="text", text="answer"))))
if case == "failed":
    emit(id=request["id"], error=dict(message="synthetic failure"))
elif case != "race":
    emit(id=request["id"], result=dict(stopReason="end_turn"))
finish()
'''


class Hub(Handler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and hub.index == len(hub.done) and hub.index < len(CASES):
            case = CASES[hub.index]
            hub.index += 1
            key = REUSE.get(case, case)
            a = dict(id=case, bot="agent-" + key, config=dict(runtime="antigravity"),
                     fixture_environment=dict(TICO_FIXTURE_CASE=case), run_session=True,
                     lease_seconds=90, after="cursor", conversation=dict(id="room", kind="chat"),
                     history=[dict(id="old", body="earlier-history", from_actor="human:fixture"),
                              dict(id="hidden", body="audience-limited", audience_limited=True),
                              dict(id="cursor", body="cursor")],
                     message=dict(id=case, from_actor="human:fixture", body="body-" + case),
                     run_header="header-" + case)
            if case == "strict":
                a["continue_thread"] = hub.keys[key]
            self.reply(dict(attempt=a))
            return
        if op == "events":
            hub.events.append(data)
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
            return
        if op == "heartbeat":
            self.reply(dict(turns_at_once=1))
            return
        if op == "started":
            hub.starts.setdefault(aid, []).append(data)
        if op == "complete":
            if aid == "failed":
                receipt = hub.records / (hub.keys[aid] + ".json")
                hub.partial = json.loads(receipt.read_text())
            hub.done[aid] = data
        self.reply({})
        if len(hub.done) == len(CASES):
            hub.end.set()


def run(root, binary, hub):
    fake = root / "fake"
    fake.mkdir()
    (fake / "antigravity.py").write_text(FAKE)
    state = root / "state-acp"
    state.mkdir(mode=0o700)
    hub.records = state / "acp-threads"
    hub.records.mkdir(mode=0o700)
    db_path = state / "runner.sqlite"
    hub.keys = {name: str(uuid4()) for name in CASES if name not in REUSE}
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE sessions(bot TEXT NOT NULL, conversation TEXT NOT NULL, runtime TEXT NOT NULL, "
                   "thread TEXT NOT NULL, PRIMARY KEY(bot,conversation,runtime))")
        for name, local in hub.keys.items():
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", ("agent-" + name, "bot", "antigravity", local))
            if name != "missing":
                receipt = hub.records / (local + ".json")
                receipt.write_text(json.dumps(dict(conversation_id="first")))
                receipt.chmod(0o600)
    (fake / "race-id").write_text(hub.keys["race"])
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="acp", capacity=1,
                  token="synthetic", projects_dir="projects", keep_warm=False)
    (root / "runner.json").write_text(json.dumps(config))
    p = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(40), f"ACP blocked at {hub.index}"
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
    for batch in hub.events:
        validate_events(batch)
    with closing(sqlite3.connect(db_path)) as db:
        saved = dict(db.execute("SELECT bot,thread FROM sessions"))
    for case in CASES:
        key = REUSE.get(case, case)
        row = hub.done[case]
        validate_completion(row)
        expected = {"strict": "interrupted", "failed": "failed", "network": "failed",
                    "race": "failed", "late": "failed"}.get(case, "completed")
        assert row["outcome"] == expected, "ACP outcome " + case
        calls = (fake / case).read_text().splitlines()
        assert calls.count("launch") == 1, "repeated launch " + case
        expected_calls = int(case not in ("strict", "network"))
        assert calls.count("session/prompt") == calls.count("checked") == expected_calls, (
            f"prompt {case}, received {calls.count('session/prompt')}, checked {calls.count('checked')}")
        assert calls.count("session/new") == int(case in ("missing", "move", "failed", "race")), "replacement " + case
        start, = hub.starts[case]
        validate_start(start)
        local = saved["agent-" + key]
        assert start["thread_id"] == local and (local != hub.keys[key]) == (key == "missing"), "local ID " + case
        receipt = hub.records / (local + ".json")
        expected_remote = "winner" if key == "race" else "second" if key in ("missing", "move", "failed") else "first"
        assert json.loads(receipt.read_text()) == dict(conversation_id=expected_remote), "remote ID " + case
        assert receipt.stat().st_mode & 0o777 == 0o600
        if case in ("move", "missing", "failed"):
            assert row["session"]["why"] == "not_found"
        if case == "failed":
            assert hub.partial == dict(conversation_id="second", needs_history=True)
        print("PASS ACP", case)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Hub) as hub:
        hub.starts, hub.keys, hub.done, hub.events, hub.end, hub.index = {}, {}, {}, [], Event(), 0
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
