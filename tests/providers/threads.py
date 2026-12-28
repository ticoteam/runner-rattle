"""Synthetic native forks, release runs and async confirmed thread changes."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from wire import validate_start, validate_completion

ROOT = Path(__file__).resolve().parents[2]
GOAL = dict(status="active", objective="case objective", updated_at="one", id="case-goal")
# provider, thread at /started, confirmed thread expected at hub, persisted thread, RunSession.why
CASES = {
    "changed": ("claude", "reserved", "real", "real", "none_saved"),
    "decline": ("claude", "reserved", "real", "real", "none_saved"),
    "afterdecline": ("claude", "real", None, "real", None),
    "same": ("claude", "reserved", None, "reserved", "none_saved"),
    "silent": ("claude", "reserved", None, None, "none_saved"),
    "freshfirst": ("claude", "reserved", "real", "real", "fresh"),
    "freshonce": ("claude", "reserved", None, "old", "fresh"),
    "forkfirst": ("claude", "reserved", "real", "real", "forked"),
    "forkonce": ("claude", "reserved", None, "old", "forked"),
    "nofork": ("pi", "reserved", None, "reserved", "fresh"),
    "replace": ("codex", "old", "new", "new", "not_found"),
    "unconfirmed": ("codex", "old", None, "old", "not_found"),
    "review": ("codex", "old", None, "old", None),
    "compact": ("codex", "old", None, "old", None),
    "unsupported": ("codex", "new", None, "new", "none_saved"),
    "supported": ("codex", "new", None, "new", None),
    "managed": ("codex", "new", None, None, "none_saved"),
}

FIXTURE = r'''
import json, os, sys

case = os.environ["TICO_FIXTURE_CASE"]

def emit(**data):
    print(json.dumps(data), flush=True)

def read():
    return json.loads(sys.stdin.readline())

def rpc(method):
    req = read()
    assert req["method"] == method
    return None if method == "initialized" else req["id"]

if case in ("review", "compact"):
    emit(id=rpc("initialize"), result={})
    rpc("initialized")
    emit(id=rpc("thread/resume"), result=dict(thread=dict(id="old")))
    req = read()
    if case == "review":
        assert req["method"] == "review/start"
        assert req["params"] == dict(threadId="old", target=dict(type="custom", instructions="only notes"))
        emit(id=req["id"], result=dict(turn=dict(id="rev")))
        emit(method="turn/started", params=dict(threadId="old", turn=dict(id="rev")))
        emit(method="turn/completed", params=dict(threadId="old", turn=dict(id="rev", status="completed")))
    else:
        assert req["method"] == "thread/compact/start"
        assert req["params"] == dict(threadId="old")
        emit(id=req["id"], result={})
elif case in ("unsupported", "supported", "managed"):
    emit(id=rpc("initialize"), result={})
    rpc("initialized")
    method = "thread/resume" if case == "supported" else "thread/start"
    emit(id=rpc(method), result=dict(thread=dict(id="new")))
    goal = rpc("thread/goal/set")
    if case == "managed":
        emit(id=goal, error=dict(message="invalid value for `sandbox_mode`: `WorkspaceWrite` is not in the allowed set [ReadOnly]"))
    else:
        if case == "unsupported":
            emit(id=goal, error=dict(message="unknown operation"))
        else:
            emit(id=goal, result=dict(goal=dict(status="active")))
        emit(id=rpc("turn/start"), result=dict(turn=dict(id="work")))
        emit(method="turn/started", params=dict(threadId="new", turn=dict(id="work")))
        if case == "supported":
            emit(method="thread/goal/updated", params=dict(threadId="new", goal=dict(
                status="completed", objective="case objective")))
        emit(method="turn/completed", params=dict(threadId="new", turn=dict(id="work", status="completed")))
elif case in ("replace", "unconfirmed"):
    emit(id=rpc("initialize"), result={})
    rpc("initialized")
    req = read()
    if req["method"] == "thread/resume":
        assert req["params"]["threadId"] == "old"
        emit(id=req["id"], error=dict(message="no rollout found for thread"))
    else:
        assert req["method"] == "thread/start"
        emit(id=req["id"], result=dict(thread=dict(id="new")))
        call = rpc("turn/start")
        if case == "replace":
            emit(id=call, result=dict(turn=dict(id="t")))
            emit(method="turn/started", params=dict(threadId="new", turn=dict(id="t")))
            emit(method="turn/completed", params=dict(threadId="new", turn=dict(id="t", status="completed")))
        else:
            emit(id=call, error=dict(message="synthetic refusal"))
elif case == "nofork":
    assert "--resume" not in sys.argv and "--fork-session" not in sys.argv
    assert sys.argv[sys.argv.index("--session-id") + 1] == "reserved"
    req = read()
    assert req["type"] == "prompt"
    emit(type="response", command="prompt", id=req["id"], success=True)
    emit(type="message_end", message=dict(role="assistant", content="done"))
    emit(type="agent_settled")
else:
    fork = case.startswith("fork")
    assert ("--fork-session" in sys.argv) == fork
    if fork:
        assert sys.argv[sys.argv.index("--resume") + 1] == "source"
    elif case == "afterdecline":
        assert sys.argv[sys.argv.index("--resume") + 1] == "real"
    else:
        assert "--resume" not in sys.argv
    if case != "afterdecline":
        assert sys.argv[sys.argv.index("--session-id") + 1] == "reserved"
    assert read()["message"]["content"][0]["text"].endswith(case)
    if case != "silent":
        emit(type="system", subtype="init", session_id="reserved" if case == "same" else "real")
        emit(type="system", subtype="init", session_id="late")
    emit(type="result", result="done")
sys.stdin.read()
'''


def agent(case):
    return "agent-" + {"afterdecline": "decline", "supported": "unsupported"}.get(case, case)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply(dict(goal=GOAL) if self.path.endswith("/goal") else [])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        if action == "claim":
            if hub.index == len(CASES) or len(hub.done) != hub.index:
                self.reply({})
                return
            case = list(CASES)[hub.index]
            hub.index += 1
            attempt = dict(id=case, bot=agent(case), thread_id="reserved",
                           config=dict(runtime=CASES[case][0]),
                           fixture_environment=dict(TICO_FIXTURE_CASE=case),
                           lease_seconds=90, run_session=True, prompt=case)
            if case.startswith("fork") or case == "nofork":
                attempt["fork_thread"] = "source"
            if case.startswith("fresh"):
                attempt["fresh_session"] = True
            if case in ("compact", "review"):
                text = "/compact keep notes" if case == "compact" else "/review only notes"
                attempt.update(compact_first=True, message=dict(body=text, refs=dict(command=case)))
            if case in ("unsupported", "supported", "managed"):
                attempt.update(chat_goal=GOAL, task=dict(goal=dict(goal_id=GOAL["id"])), run_failure=True)
            self.reply(dict(attempt=attempt))
        elif action == "events":
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif action == "heartbeat":
            self.reply(dict(turns_at_once=1, features=dict(attempt_thread=True)))
        elif action in ("started", "thread", "complete"):
            hub.calls.setdefault(aid, []).append((action, data, self.headers.get("Idempotency-Key")))
            if action == "complete":
                hub.done[aid] = data
            self.reply({}, 503 if aid == "decline" and action == "thread" else 200)
            if len(hub.done) == len(CASES):
                hub.end.set()
        else:
            self.reply({})


def run(root, binary, hub):
    (root / "fake").mkdir()
    for runtime in ("claude", "pi", "codex"):
        (root / "fake" / (runtime + ".py")).write_text(FIXTURE)
    (root / "state-test").mkdir(mode=0o700)
    db_path = root / "state-test/runner.sqlite"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE sessions(bot TEXT NOT NULL, conversation TEXT NOT NULL, runtime TEXT NOT NULL, "
                   "thread TEXT NOT NULL, PRIMARY KEY(bot,conversation,runtime))")
        for case in ("freshonce", "forkonce", "replace", "unconfirmed", "review", "compact"):
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (agent(case), "bot", CASES[case][0], "old"))
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="test", projects_dir="projects",
               token="synthetic", keep_warm=False, capacity=1, features=dict(attempt_thread=True))
    (root / "runner.json").write_text(json.dumps(cfg))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(45), f"thread cases stopped at {hub.index}"
        child.terminate()
        assert child.wait(timeout=10) == 0, "thread shutdown"
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    with closing(sqlite3.connect(db_path)) as db:
        saved = dict(db.execute("SELECT bot,thread FROM sessions"))
    for case, (_, start, confirmed, kept, reason) in CASES.items():
        calls = hub.calls[case]
        expected = ["started", "thread", "complete"] if confirmed else ["started", "complete"]
        actions = [action for action, _, _ in calls]
        assert actions == expected, "thread order " + case + " " + ",".join(actions)
        validate_start(calls[0][1])
        assert calls[0][1]["thread_id"] == start, "started " + case
        if confirmed:
            assert calls[1][1:] == ({"thread_id": confirmed}, "thread:" + case), "confirmation " + case
        row = hub.done[case]
        validate_completion(row)
        expected = "failed" if case in ("unconfirmed", "managed") else "completed"
        assert row["outcome"] == expected, "outcome " + case
        if case == "managed":
            assert row["failure"]["code"] == "codex_requirements"
        assert row["session"]["why"] == reason, "session " + case
        assert saved.get(agent(case)) == kept, "persistence " + case
        print("PASS provider thread", case)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.done, hub.calls, hub.index, hub.end = {}, {}, 0, Event()
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
