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

from wire import validate_start, validate_completion, validate_events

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
    "expired": ("pi", None, None, None, None),
    "heldexpired": ("pi", None, None, None, None),
    "heldnone": ("pi", None, None, None, None),
    "heldready": ("pi", "reserved", None, None, "fallback_side"),
    "heldmanaged": ("pi", "new", None, None, "fallback_side"),
    "heldrefused": ("pi", "reserved", None, None, "fallback_side"),
    "shortlimit": ("pi", None, None, None, None),
    "mirror": ("claude", "reserved", "mirror-id", None, "none_saved"),
    "mirroragain": ("claude", "mirror-id", None, None, None),
}

FIXTURE = r'''
import json, os, sys
from pathlib import Path

case = os.environ["TICO_FIXTURE_CASE"]
with (Path(__file__).parent / (case + ".launch")).open("a") as log:
    log.write("launch\n")

def emit(**data):
    print(json.dumps(data), flush=True)

def read():
    return json.loads(sys.stdin.readline())

def rpc(method):
    req = read()
    assert req["method"] == method
    return None if method == "initialized" else req["id"]

if case in ("mirror", "mirroragain"):
    assert Path(__file__).stem == "claude"
    if case == "mirroragain":
        assert sys.argv[sys.argv.index("--resume") + 1] == "mirror-id"
    else:
        assert "--resume" not in sys.argv
    assert read()["message"]["content"][0]["text"] == case
    emit(type="system", subtype="init", session_id="mirror-id")
    emit(type="result", result="completed once")
elif case == "heldmanaged":
    emit(id=rpc("initialize"), result={})
    rpc("initialized")
    emit(id=rpc("thread/start"), result=dict(thread=dict(id="new")))
    emit(id=rpc("turn/start"), error=dict(
        message="invalid value for `approval_policy`: `Granular(detail)` is not in the allowed set [OnRequest]"))
elif case in ("review", "compact"):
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
elif case in ("nofork", "heldready"):
    if case == "heldready":
        assert sys.argv[sys.argv.index("--model") + 1] == "fixture-fallback"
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
    return "agent-" + {"afterdecline": "decline", "supported": "unsupported", "mirroragain": "mirror"}.get(case, case)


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
            if case in ("mirror", "mirroragain"):
                attempt["config"].update(fallback=dict(harness="pi", model="fixture"))
            if case.startswith("held") or case in ("expired", "shortlimit"):
                config = attempt["config"]
                config.update(model="fixture-primary", max_run_minutes=2880)
                attempt["synthetic_gateway_age_ms"] = 0
                if case.startswith("held"):
                    config.update(primary_held="2099-01-01T00:00:00Z")
                    if case != "heldnone":
                        config.update(fallback=dict(harness="pi", model="fixture-fallback"))
                    if case == "heldexpired":
                        attempt["synthetic_gateway_fallback_elapsed_ms"] = 2 * 86400000
                    if case == "heldmanaged":
                        config["fallback"]["harness"] = "codex"
                        attempt.update(run_failure=True)
                    if case == "heldrefused":
                        attempt["start_reservation_seconds"] = 180
                if case == "expired":
                    attempt["synthetic_gateway_age_ms"] = 2 * 86400000
                if case == "shortlimit":
                    config["max_run_minutes"] = 0
            self.reply(dict(attempt=attempt))
        elif action == "events":
            hub.events.setdefault(aid, []).extend(data["events"])
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif action == "heartbeat":
            self.reply(dict(turns_at_once=1, features=dict(attempt_thread=True)))
        elif action == "start-place" and aid == "heldrefused":
            hub.waits += 1
            self.reply(dict(reserved=True))
        elif action in ("started", "thread", "complete"):
            hub.calls.setdefault(aid, []).append((action, data, self.headers.get("Idempotency-Key")))
            if action == "started" and aid == "heldrefused":
                self.reply(dict(error=dict(code="start_wait", message="fixture refused")), 409)
                return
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
        db.execute("CREATE TRIGGER unavailable BEFORE INSERT ON sessions WHEN NEW.thread='mirror-id' "
                   "BEGIN SELECT RAISE(FAIL, 'fixture-only failure'); END")
        for case in ("freshonce", "forkonce", "replace", "unconfirmed", "review", "compact"):
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (agent(case), "bot", CASES[case][0], "old"))
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="test", projects_dir="projects",
               token="synthetic", keep_warm=False, capacity=1, features=dict(attempt_thread=True))
    (root / "runner.json").write_text(json.dumps(cfg))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(75), f"thread cases stopped at {hub.index}"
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
        if case == "heldrefused":
            assert [c[0] for c in calls] == ["started"] * 5 + ["complete"]
            assert hub.waits >= 5
            for i, (_, body, key) in enumerate(calls[:-1]):
                validate_start(body)
                assert body == calls[0][1] and body["thread_id"] == "reserved"
                assert key == "started:heldrefused" + (f":{i}" if i else "")
            row = hub.done[case]
            validate_completion(row)
            assert row["outcome"] == "interrupted" and row["primary_held"]
            assert "limited" not in row and "fallback" not in row
            assert not (root / "fake" / (case + ".launch")).exists()
            assert agent(case) not in saved
            print("PASS provider thread", case)
            continue
        if not start or case == "heldready":
            events = hub.events[case]
            validate_events({"events": events})
            notes = [row["payload"] for row in events if row["kind"] == "diagnostic"]
            clamped = [n for n in notes if "24 hours from when it received its key" in n.get("text", "")]
            assert len(clamped) == (0 if case == "shortlimit" else 1), "gateway clamp " + case
            assert any(n.get("fallback") == "pi" for n in notes) == (case in ("heldexpired", "heldready"))
            if case in ("expired", "heldexpired", "shortlimit"):
                reason_label = ("max_run_minutes (0 minutes)" if case == "shortlimit"
                                else "Gateway credential lifetime (24 hours)")
                assert any(n.get("end_reason") == "Timeout: " + reason_label for n in notes)
                marker = "fallback harness interrupted" if case == "heldexpired" else "Tico Gateway run time limit reached"
                assert any(marker in n.get("text", "") for n in notes)
            row = hub.done[case]
            validate_completion(row)
            assert row.get("primary_held", False) == case.startswith("held")
            trace = root / "fake" / (case + ".launch")
            if not start:
                assert [name for name, _, _ in calls] == ["complete"], "expired start " + case
                assert not trace.exists() and agent(case) not in saved, "expired launch " + case
                assert row["outcome"] == "failed" and not row.get("fallback")
                assert row.get("limited", False) == case.startswith("held")
                print("PASS provider thread", case)
                continue
            assert trace.read_text().splitlines() == ["launch"] and row.get("fallback") == "pi"
        expected = ["started", "thread", "complete"] if confirmed else ["started", "complete"]
        actions = [action for action, _, _ in calls]
        assert actions == expected, "thread order " + case + " " + ",".join(actions)
        validate_start(calls[0][1])
        assert calls[0][1]["thread_id"] == start, "started " + case
        if confirmed:
            assert calls[1][1:] == ({"thread_id": confirmed}, "thread:" + case), "confirmation " + case
        row = hub.done[case]
        validate_completion(row)
        expected = "failed" if case in ("unconfirmed", "managed", "heldmanaged") else "completed"
        assert row["outcome"] == expected, "outcome " + case
        if case == "managed":
            assert row["failure"]["code"] == "codex_requirements"
        if case == "heldmanaged":
            assert row["failure"]["code"] == "codex_requirements"
            assert row["limited"] and row["primary_held"] and "fallback" not in row
            assert "login held" in row["text"] and "approval policy `Granular`" in row["text"]
            assert "detail" not in row["text"]
        if case in ("mirror", "mirroragain"):
            assert row["text"] == "completed once" and "fallback" not in row
            assert (root / "fake" / (case + ".launch")).read_text().splitlines() == ["launch"]
            warnings = [e["payload"]["text"] for e in hub.events[case] if e["kind"] == "diagnostic"]
            assert len(warnings) == 1 and "Completed turn kept" in warnings[0]
            assert "fixture-only failure" not in warnings[0]
        assert row["session"]["why"] == reason, "session " + case
        assert saved.get(agent(case)) == kept, "persistence " + case
        print("PASS provider thread", case)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.done, hub.calls, hub.events, hub.index, hub.end = {}, {}, {}, 0, Event()
        hub.waits = 0
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
