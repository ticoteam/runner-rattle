"""Supervised recovery before a prompt has been accepted. Uses local fakes only."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from wire import validate_completion

ROOT = Path(__file__).resolve().parents[2]
# case -> provider, number of attempts to resume, reason on completion
CASES = {
    "transient": ("codex", 2, None),
    "refusal": ("codex", 2, "resume_failed"),
    "missing": ("codex", 1, "not_found"),
    "compact": ("codex", 1, "compacted"),
    "compactfail": ("codex", 1, "compact_failed"),
    "claude": ("claude", 1, "compacted"),
    "pi": ("pi", 1, "compacted"),
    "cannotstart": ("codex", 1, "not_found"),
    "continued": ("codex", 1, None),
    "mismatch": ("codex", 1, None),
    "requirements": ("codex", 1, None),
    "restore": ("claude", 1, "not_found"),
    "eofdone": ("claude", 1, None),
    "eofmissing": ("claude", 1, "not_found"),
    "eofcrash": ("claude", 1, None),
    "required": ("claude", 1, None),
    "transcript": ("codex", 1, None),
    "replacement": ("codex", 0, "resume_failed"),
}

FIXTURE = r'''
import json, os, sys
from pathlib import Path

case = os.environ["TICO_FIXTURE_CASE"]
trace = Path(__file__).parent / (case + ".actions")

def record(word):
    with trace.open("a") as file:
        file.write(word + "\n")

def emit(**fields):
    print(json.dumps(fields), flush=True)

def incoming():
    return json.loads(sys.stdin.readline())

def linger():
    import signal
    os.close(1)
    while True:
        signal.pause()

def rpc(method):
    req = incoming()
    assert req["method"] == method
    return req

def refused(req, reason):
    emit(id=req["id"], error=dict(message=reason))
    sys.stdin.read()
    sys.exit(0)

if case == "pi":
    assert sys.argv[sys.argv.index("--session-id")+1] == "original"
    record("resume")
    assert incoming()["type"] == "compact"
    record("compact")
    emit(type="compaction_end", reason="manual", result=dict(usage=dict(input=1, output=1)))
    assert incoming()["message"] == case
    record("prompt")
    emit(type="message_end", message=dict(role="assistant", content="done"))
    emit(type="agent_settled")
elif case in ("restore", "required", "eofdone", "eofmissing", "eofcrash"):
    resumed = "--resume" in sys.argv
    option = "--resume" if resumed else "--session-id"
    assert sys.argv[sys.argv.index(option)+1] == "original"
    record("resume" if resumed else "new")
    prompt = incoming()["message"]["content"][0]["text"]
    assert prompt.endswith(case)
    if not resumed:
        assert "New session: your previous session here was not on this computer" in prompt
    record("prompt")
    if case == "restore":
        assert Path(os.environ["TICO_LEASE_FILE"]).read_text() == "fixture-restore"
        for name in ("first", "second"):
            steer = incoming()
            assert steer["uuid"] == name and steer["priority"] == "next"
            assert "fixture " + name in steer["message"]["content"][0]["text"]
            if not resumed:
                emit(type="user", isReplay=True, uuid=steer["uuid"])
            record(name)
    if resumed and case not in ("eofdone", "eofcrash"):
        emit(type="result", is_error=True, errors=["No conversation found with session ID: original"])
        if case == "eofmissing":
            linger()
        sys.exit(1)
    emit(type="system", subtype="init", session_id="original")
    emit(type="result", result="done")
    if case == "eofdone":
        linger()
    if case == "eofcrash":
        sys.exit(7)
elif case == "claude":
    assert sys.argv[sys.argv.index("--resume")+1] == "original"
    record("resume")
    assert incoming()["message"]["content"][0]["text"] == "/compact"
    record("compact")
    emit(type="system", subtype="init", session_id="original")
    emit(type="result", result="compaction-only")
    assert incoming()["message"]["content"][0]["text"] == case
    record("prompt")
    emit(type="result", result="done")
else:
    emit(id=rpc("initialize")["id"], result={})
    rpc("initialized")
    start = incoming()
    if start["method"] == "thread/resume":
        record("resume")
        assert start["params"]["threadId"] == "original"
        if case == "requirements":
            refused(start, "invalid value for `sandbox_mode`: `WorkspaceWrite { roots: [fixture-marker] }` is not in the allowed set [ReadOnly]")
        if case == "mismatch":
            emit(id=start["id"], result=dict(thread=dict(id="different")))
            if sys.stdin.readline():
                record("unexpected")
            sys.exit(0)
        if case in ("missing", "cannotstart", "continued"):
            refused(start, "no rollout found for thread")
        if case == "refusal" or (case == "transient" and trace.read_text().count("resume") == 1):
            refused(start, "app server busy")
        thread = "original"
    else:
        assert start["method"] == "thread/start"
        record("new")
        if case == "cannotstart":
            refused(start, "new session unavailable")
        thread = "replacement"
    emit(id=start["id"], result=dict(thread=dict(id=thread)))
    if case in ("compact", "compactfail") and thread == "original":
        compact = rpc("thread/compact/start")
        record("compact")
        if case == "compactfail":
            refused(compact, "context too large")
        emit(id=compact["id"], result={})
        emit(method="thread/compacted", params=dict(threadId=thread))
    first = rpc("turn/start")
    text = first["params"]["input"][0]["text"]
    assert text.endswith(case) and ("New session:" in text) == (thread == "replacement")
    record("prompt")
    emit(id=first["id"], result=dict(turn=dict(id="request")))
    emit(method="turn/started", params=dict(threadId=thread, turn=dict(id="request")))
    result = dict(id="request", status="completed")
    if case == "transcript":
        result.update(status="failed", error=dict(message="invalid_encrypted_content"))
    emit(method="turn/completed", params=dict(threadId=thread, turn=result))
sys.stdin.read()
'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid = self.path.split("/")[-2]
        if self.path.endswith("/claim"):
            if hub.index == len(CASES) or len(hub.done) != hub.index:
                self.reply({})
                return
            case = list(CASES)[hub.index]
            hub.index += 1
            provider = CASES[case][0]
            job = dict(id=case, bot="agent-" + case, config=dict(runtime=provider),
                       fixture_environment=dict(TICO_FIXTURE_CASE=case), run_session=True,
                       lease_seconds=90, prompt=case,
                       compact_first=case in ("compact", "compactfail", "claude", "pi", "continued"))
            if case in ("continued", "mismatch", "required"):
                job.update(continue_thread="original")
            if case == "restore":
                job.update(synthetic_lease=True)
            if case == "requirements":
                job.update(run_failure=True)
            if case == "replacement":
                job["bot"] = "agent-transcript"
            self.reply(dict(attempt=job))
        elif self.path.endswith("/inputs") and aid == "restore":
            self.reply(dict(messages=[dict(id=name, from_actor="human:demo", body="fixture " + name)
                                      for name in ("first", "second")]))
        elif self.path.endswith("/ack"):
            hub.receipts.append(self.path.split("/")[-2])
            self.reply({})
        elif self.path.endswith("/events"):
            hub.events.setdefault(aid, []).extend(data["events"])
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/complete"):
            hub.done[aid] = data
            self.reply({})
            if len(hub.done) == len(CASES):
                hub.end.set()
        elif self.path.endswith("/heartbeat"):
            self.reply(dict(turns_at_once=1))
        else:
            self.reply({})


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def run(root, binary, server):
    (root / "fake").mkdir()
    for provider in ("claude", "pi", "codex"):
        (root / "fake" / (provider + ".py")).write_text(FIXTURE)
    (root / "state-test").mkdir(mode=0o700)
    database = root / "state-test/runner.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE sessions(bot TEXT NOT NULL, conversation TEXT NOT NULL, runtime TEXT NOT NULL, "
                   "thread TEXT NOT NULL, PRIMARY KEY(bot,conversation,runtime))")
        db.executemany("INSERT INTO sessions VALUES(?,?,?,?)",
                       [("agent-" + case, "bot", item[0], "original") for case, item in CASES.items()])
    config = dict(url=f"http://127.0.0.1:{server.server_port}", runner_id="test", projects_dir="projects",
                  token="synthetic", keep_warm=False, capacity=1)
    (root / "runner.json").write_text(json.dumps(config))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        check(server.end.wait(65), f"session recovery stopped at case {server.index}")
        child.terminate()
        check(child.wait(timeout=10) == 0, "session recovery shutdown")
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    with closing(sqlite3.connect(database)) as db:
        saved = dict(db.execute("SELECT bot,thread FROM sessions"))
    check((root / "state-test/warm/turn-restore/lease-token").read_text() == "", "restoration fixture released")
    for case, (_, count, why) in CASES.items():
        row = server.done[case]
        validate_completion(row)
        expected = ["resume"] * count
        if why in ("compacted", "compact_failed"):
            expected.append("compact")
        fresh = why in ("not_found", "compact_failed", "resume_failed")
        if fresh:
            expected.append("new")
        if case not in ("cannotstart", "continued", "mismatch", "requirements"):
            expected.append("prompt")
        if case == "restore":
            expected = ["resume", "prompt", "first", "second", "new", "prompt", "first", "second"]
            check(server.receipts == ["first", "second"], "follow-up receipts")
        if case == "eofmissing":
            expected = ["resume", "prompt", "new", "prompt"]
        if case in ("eofmissing", "eofdone"):
            check(row["text"] == "done", "successful output after pipe close")
        if case == "eofcrash":
            events = server.events[case]
            check(not any(event["kind"] == "message" and event["payload"].get("final") for event in events),
                  "failure published a final answer")
            error, = [event["payload"] for event in events if event["kind"] == "error"]
            check(error["error"] == "done" and "exit_code" not in error and not error.get("process_exit"),
                  "failed answer should retain the provider's description")
        trace = root / "fake" / (case + ".actions")
        check(trace.exists() and trace.read_text().splitlines() == expected, "session actions " + case)
        status = {"cannotstart": "failed", "continued": "interrupted", "mismatch": "interrupted", "eofcrash": "failed",
                  "requirements": "failed", "required": "interrupted", "transcript": "failed"}.get(case, "completed")
        check(row["outcome"] == status, "session outcome " + case)
        check(row["session"]["why"] == why, "session reason " + case)
        replacement = (fresh and case not in ("cannotstart", "restore", "eofmissing")) or case == "transcript"
        key = "agent-transcript" if case == "replacement" else "agent-" + case
        check(saved[key] == ("replacement" if replacement else "original"), "saved thread " + case)
        if case == "requirements":
            check("fixture-marker" not in json.dumps(server.events[case]), "managed path exposed")
            check("sandbox mode `WorkspaceWrite`" in row["text"] and "fixture-marker" not in row["text"],
                  "unsafe managed policy explanation")
            check(row["failure"]["code"] == "codex_requirements" and not row["failure"]["retryable"],
                  "managed setting not classified")
        if case == "transcript":
            check(any(e["kind"] == "diagnostic" and "refused this session" in e["payload"]["text"]
                      for e in server.events[case]), "missing refusal diagnostic")
        if fresh and case != "replacement":
            check(any(x["kind"] == "diagnostic" for x in server.events[case]), "missing recovery notice")
        if case == "claude":
            check("compaction-only" not in json.dumps([row, server.events[case]]), "compaction response escaped")
        print("PASS session recovery", case)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.done, hub.events, hub.index, hub.end = {}, {}, 0, Event()
        hub.receipts = []
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
