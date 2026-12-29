"""Exercise the pinned updater reader against a real disposable runner.sqlite."""
import ast
import contextlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS))
from fixture_calls import record as record_call
from restart import PI, Endpoint, crash
import artifacts
import drive
import steps
import stops

assert __debug__
PIN = "c4cf6bd11319fd042c6d2156ad8bdc991ba35327"
BINARY = Path(sys.argv[1]).resolve()


def reader(reference):
    data = subprocess.check_output(["git", "-C", reference, "show",
                                    PIN + ":runner_support/release_update.py"])
    function, = (node for node in ast.parse(data).body
                 if isinstance(node, ast.FunctionDef) and node.name == "in_flight")
    namespace = dict(contextlib=contextlib, Path=Path)
    exec(compile(ast.Module([function], type_ignores=[]), "<pinned in_flight>", "exec"), namespace)
    return namespace["in_flight"]


in_flight = reader(sys.argv[2])


def definitions(filename):
    data = subprocess.check_output(["git", "-C", sys.argv[2], "show",
                                    PIN + ":contracts/runner/" + filename])
    return json.loads(data)["$defs"]


REQUEST = definitions("requests.json")
ANSWER = definitions("wire.json")


def sqlite_release():
    versions = subprocess.check_output(["git", "-C", sys.argv[2], "show", PIN + ":docker/versions.env"],
                                       text=True)
    pin, = re.findall(r"""^SQLITE_VERSION=["']?([0-9]+(?:\.[0-9]+)+)["']?[ \t]*(?:#.*)?$""", versions, re.M)
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        actual, = db.execute("SELECT sqlite_version()").fetchone()
    assert actual == sqlite3.sqlite_version
    print("SQLite host and pinned image versions", actual, pin,
          "same" if actual == pin else "known mismatch", flush=True)


def closed(shape, obj):
    assert set(shape["required"]) <= obj.keys() <= shape["properties"].keys()


def wire_checks(hub):
    for key, aid, op, body in hub.transfers:
        if op == "events":
            closed(REQUEST["EventBatch"], body)
            batch = body["events"]
            limits = REQUEST["EventBatch"]["properties"]["events"]
            assert limits["minItems"] <= len(batch) <= limits["maxItems"]
            first, last = batch[0]["seq"], batch[-1]["seq"]
            assert key == f"events:{aid}:{first}:{last}"
            assert [e["seq"] for e in batch] == list(range(first, last+1))
            for event in batch:
                closed(REQUEST["Event"], event)
                assert type(event["seq"]) is int and event["seq"] >= 1
                assert event["kind"] in REQUEST["Event"]["properties"]["kind"]["enum"]
                assert isinstance(event["payload"], dict)
        else:
            assert key == f"complete:{aid}"
            closed(REQUEST["Completion"], body)
            assert body["outcome"] in REQUEST["Completion"]["properties"]["outcome"]["enum"]
            assert type(body["last_seq"]) is int and body["last_seq"] >= 0
            if "limited" in body:
                assert isinstance(body["limited"], bool)
    assert hub.transfers


def reference_tables(reference):
    source = subprocess.check_output(["git", "-C", reference, "show",
                                      PIN + ":runner-rs/src/state.rs"], text=True)
    ddl = source.split("pub const SCHEMA: &str =", 1)[1].split('";', 1)[0]
    tables = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)\(", ddl)
    assert "attempts" in tables and "close_transcript_pending" in tables
    return sorted(tables)


def select(directory, sql, params=()):
    with contextlib.closing(sqlite3.connect((directory / "runner.sqlite").as_uri() + "?mode=ro",
                                           uri=True)) as db:
        return db.execute(sql, params).fetchall()


def phase(directory):
    return select(directory, "SELECT phase FROM attempts WHERE id='active'")[0][0]


class Hub(Endpoint):
    def refusal(self, status, code, retryable=False):
        envelope = dict(error=dict(code=code, detail="synthetic refusal", retryable=retryable))
        closed(ANSWER["ErrorEnvelope"], envelope)
        raw = json.dumps(envelope).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            self.server.startup.set()
            self.server.resume.wait(8)
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        path = self.path[8:]
        hub = self.server
        if path == "runners/heartbeat":
            return self.answer(dict(turns_at_once=1, features=hub.features))
        if path == "jobs/claim" and not hub.claimed:
            hub.claimed = True
            if hub.session_job:
                return self.answer(dict(attempt=hub.session_job))
            return self.answer(dict(attempt=dict(id="active", bot="pi", prompt="synthetic",
                                                 attempt_credential="synthetic-only",
                                                 config=dict(runtime="pi"), lease_seconds=90)))
        if path.startswith("attempts/"):
            _, aid, operation = path.split("/", 2)
            if operation in ("events", "complete"):
                hub.transfers.append((self.headers.get("Idempotency-Key"), aid, operation, body))
            if operation == "started":
                hub.launches.append(aid)
                hub.thread = body.get("thread_id")
                hub.starting.set()
                hub.accept.wait(8)
            if operation == "inputs" and hub.slow_inputs and not hub.read_started.is_set():
                hub.read_started.set()
                time.sleep(2)
                hub.read_finished.set()
                return self.answer({})
            if operation == "renew" and hub.lose.is_set():
                hub.lost.set()
                self.send_response(403)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if operation == "events":
                if hub.slow_inputs and not hub.first_text.is_set() and any(
                        row["kind"] == "delta" for row in body["events"]):
                    hub.first_text_at = time.monotonic()
                    hub.first_text.set()
                    time.sleep(.05)
                if aid == "gap":
                    return self.refusal(409, "event_gap")
                if aid == "pressure" and body["events"][0]["seq"] == 1301 and not hub.received.is_set():
                    hub.received.set()
                    hub.disconnect.wait(12)
                    self.close_connection = True
                    return
                if hub.stall:
                    kinds = {event["kind"] for event in body["events"]}
                    if "delta" in kinds and not hub.first.is_set():
                        hub.first.set()
                        hub.allow_first.wait(8)
                    if "tool" in kinds and not hub.control.is_set():
                        hub.arrived = time.monotonic()
                        hub.control.set()
                        if hub.stall == "stall-crash":
                            # The first tool upload was stored. Lose its
                            # answer, then accept the duplicate after restart.
                            hub.release_control.wait(8)
                            self.close_connection = True
                            return
                hub.rows.setdefault(aid, []).extend(body["events"])
                answer = dict(ack_seq=body["events"][-1]["seq"], historical=hub.lost.is_set())
                closed(ANSWER["EventsAnswer"], answer)
                return self.answer(answer)
            if operation == "complete":
                hub.completed.setdefault(aid, []).append(body)
                if aid == "refused":
                    return self.refusal(422, "validation")
                if aid == "old-wire":
                    hub.retries.append(time.monotonic())
                    if len(hub.retries) == 1:
                        return self.refusal(429, "busy", True)
                answer = dict(attempt_id=aid, outcome=body["outcome"], message=None)
                if hub.lost.is_set():
                    answer["filed"] = True
                closed(ANSWER["CompleteAnswer"], answer)
                return self.answer(answer)
        self.answer({})


def wait_for(condition, proc, timeout=12):
    until = time.monotonic() + timeout
    while not condition():
        assert proc.poll() is None, "runner exited early"
        assert time.monotonic() < until, "state transition timed out"
        time.sleep(.015)


@contextlib.contextmanager
def running(root, host=None):
    args = [sys.executable, host or TESTS.parent / "supervisor.py", "--root", root,
            "--binary", BINARY, "run"]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                assert proc.wait(timeout=12) == 0
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise


def active(root, hub, case):
    directory = root / "state-test"
    if case == "aborted":
        (root / "fake/pi.py").write_text(PI.replace("emit(type='agent_settled')",
                                                    "emit(type='agent_settled', aborted=True)"))
    with running(root) as proc:
        wait_for(hub.starting.is_set, proc)
        assert phase(directory) == "claimed" and in_flight(directory) == 1
        payload, = select(directory, "SELECT payload FROM attempts")[0]
        assert "attempt_credential" not in json.loads(payload)
        assert directory.stat().st_mode & 0o777 == 0o700
        assert (directory / "runner.sqlite").stat().st_mode & 0o777 == 0o600
        hub.accept.set()
        wait_for(lambda: hub.rows.get("active"), proc)
        # The runner can upload its start event before the process runs.
        # Gate the crash on the fake provider's own committed observation.
        marker = root / "starts"
        wait_for(lambda: marker.is_file() and "started" in marker.read_text(), proc)
        assert phase(directory) == "running" and in_flight(directory) == 1
        if case == "crash":
            crash(proc, BINARY)
            assert in_flight(directory) == 1
        else:
            if case == "loss":
                hub.lose.set()
                wait_for(hub.lost.is_set, proc)
                assert in_flight(directory) == 1  # still executing during salvage
            else:
                (root / "append").touch()
            wait_for(lambda: phase(directory) == "synced", proc, 25)
            assert in_flight(directory) == 0
    if case == "crash":
        hub.startup.clear()
        hub.resume.clear()
        with running(root) as proc:
            wait_for(hub.startup.is_set, proc)
            # Startup reconciliation must never hide an unsealed attempt.
            assert in_flight(directory) == 1
            hub.resume.set()
            wait_for(lambda: phase(directory) == "synced", proc)
            assert in_flight(directory) == 0
    assert hub.launches == ["active"] and (root / "starts").read_text().count("started") == 1
    completion, = hub.completed["active"]
    assert completion["outcome"] == ("completed" if case == "complete" else "interrupted")
    if case in ("complete", "aborted", "crash"):
        notices = [event for event in hub.rows["active"] if event["kind"] == "diagnostic"
                   and event["payload"].get("interruption_complete") is True]
        assert len(notices) == int(case == "aborted")
    ack, result = select(directory, "SELECT ack,completion FROM attempts")[0]
    stored = json.loads(result)
    for key in ("thread_id", "error"):
        stored.pop(key, None)
    if stored.get("limited") is None:
        stored.pop("limited", None)
    assert stored == completion and ack == completion["last_seq"]
    if hub.features["run_timings"]:
        facts = completion["timings"]
        closed(REQUEST["RunTimings"], facts)
        assert 0 < facts["claimed_at"] <= time.time()
        phases = facts["phases"]
        assert phases["claimed"] == 0 and phases["model_done"] >= phases["acknowledged"]
        assert len(phases) <= 40 and all(len(name) <= 40 and type(ms) is int and 0 <= ms <= 10**9
                                         for name, ms in phases.items())
        if hub.features["run_timings_turn"]:
            assert facts["warm"] is False
            assert phases["model_done"] >= phases["first_text"] >= phases["first_output"]
        else:
            assert "warm" not in facts and "model_calls" not in facts
    else:
        assert "timings" not in completion
    assert select(directory, "SELECT count(*) FROM events") == [(ack,)]


def imported(root, hub):
    directory = root / "state-test"
    directory.mkdir(mode=0o700)
    done = dict(outcome="completed", text="saved", last_seq=2)
    # Populate a pre-existing compatible data subset independently of the bridge.
    with contextlib.closing(sqlite3.connect(directory / "runner.sqlite")) as db:
        db.executescript("""
            CREATE TABLE attempts(id TEXT PRIMARY KEY,payload TEXT NOT NULL,phase TEXT NOT NULL,
                                  completion TEXT,ack INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE events(attempt_id TEXT,seq INTEGER,kind TEXT,payload TEXT,PRIMARY KEY(attempt_id,seq));
            CREATE TABLE import_cursors(source TEXT PRIMARY KEY,cursor TEXT NOT NULL);
            CREATE TABLE sessions(bot TEXT,conversation TEXT,runtime TEXT,thread TEXT,PRIMARY KEY(bot,conversation,runtime));
            CREATE TABLE session_sizes(thread TEXT PRIMARY KEY,turns INTEGER,last_input INTEGER);
            CREATE TABLE imports(source TEXT,external_id TEXT,phase TEXT,meeting_id TEXT,PRIMARY KEY(source,external_id));
            CREATE TABLE close_transcript_pending(resource_type TEXT,external_id TEXT,created TEXT,
                                                 last_checked TEXT,PRIMARY KEY(resource_type,external_id));
            INSERT INTO import_cursors VALUES ('fixture','page');
            INSERT INTO sessions VALUES ('test','legacy','pi','thread');
            INSERT INTO session_sizes VALUES ('thread',7,42);
            INSERT INTO imports VALUES ('fixture','item','saved','meeting');
            INSERT INTO close_transcript_pending VALUES ('call','item','first','second');
        """)
        for aid, state in (("active", "running"), ("waiting", "claimed"), ("saved", "uploading"),
                           ("done", "synced"), ("old", "historical"), ("partial", "running")):
            receipt = dict(id=aid, burst_repository="fixture") if aid in ("active", "waiting") else dict(id=aid)
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)",
                       (aid, json.dumps(receipt), state, json.dumps(done) if aid == "saved" else None,
                        1 if aid in ("active", "saved") else 0))
        for aid in ("active", "saved"):
            for seq in (1, 2):
                db.execute("INSERT INTO events VALUES(?,?,?,?)",
                           (aid, seq, "delta", json.dumps(dict(text=str(seq)))))
        db.commit()
    # Emulate a crash between journal fsync and the corresponding SQL commit.
    row = dict(seq=1, kind="delta", payload=dict(text="late"))
    (directory / "partial.outbox").write_text(json.dumps(dict(op="events", ack=0, data=[row])) + "\n")
    assert in_flight(directory) == 3
    hub.claimed = True
    hub.resume.clear()
    with running(root) as proc:
        wait_for(hub.startup.is_set, proc)
        assert in_flight(directory) == 3
        hub.resume.set()
        wait_for(lambda: select(directory, "SELECT count(*) FROM attempts WHERE phase='synced'") == [(5,)], proc)
        assert in_flight(directory) == 0
    assert not hub.launches and not (root / "starts").exists()
    assert set(hub.completed) == {"active", "saved", "waiting", "partial"}
    assert hub.completed["saved"] == [done]
    assert hub.completed["active"][0]["burst_checkout"] == "unpublished"
    assert "burst_checkout" not in hub.completed["waiting"][0]
    assert hub.completed["waiting"][0]["last_seq"] == 0
    for aid in ("active", "waiting", "partial"):
        assert hub.completed[aid][0]["outcome"] == "interrupted"
    assert hub.rows["partial"] == [row]
    for aid in ("active", "saved"):
        assert hub.rows[aid] == [dict(seq=2, kind="delta", payload=dict(text="2"))]
    assert select(directory, "SELECT count(*) FROM events") == [(5,)]
    assert select(directory, "PRAGMA journal_mode") == [("wal",)]
    assert [name for name, in select(directory, "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")] == reference_tables(sys.argv[2])
    assert select(directory, "SELECT count(*) FROM sqlite_master WHERE type='index' AND name='attempts_unfinished'") == [(1,)]
    assert select(directory, "SELECT * FROM sessions") == [("test", "legacy", "pi", "thread")]
    assert select(directory, "SELECT * FROM session_sizes") == [("thread", 7, 42)]
    assert select(directory, "SELECT * FROM import_cursors") == [("fixture", "page")]
    assert select(directory, "SELECT * FROM imports") == [("fixture", "item", "saved", "meeting")]
    assert select(directory, "SELECT * FROM close_transcript_pending") == [("call", "item", "first", "second")]

    # A conflicting committed event must stop startup before any hub traffic.
    hub.startup.clear()
    with contextlib.closing(sqlite3.connect(directory / "runner.sqlite")) as db:
        db.execute("UPDATE attempts SET phase='running',completion=NULL WHERE id='active'")
        db.execute("UPDATE events SET payload='{}' WHERE attempt_id='active' AND seq=1")
        db.commit()
    with running(root) as proc:
        assert proc.wait(timeout=8) == 1
    assert not hub.startup.is_set() and in_flight(directory) == 1
    assert select(directory, "SELECT payload FROM events WHERE attempt_id='active' AND seq=1") == [("{}",)]


def retention_and_refresh(root, hub):
    import sqlite_bridge
    state = root / "state-test"
    state.mkdir(mode=0o700)
    path = state / "runner.sqlite"
    assert sqlite_bridge.action(root, dict(directory="state-test", statements=[["schema", []]])) == {"rows": []}
    hub.claimed = True
    hub.resume.clear()
    with contextlib.closing(sqlite3.connect(path)) as db:
        # Free a majority of pages before this registration opens.
        db.execute("CREATE TABLE reclaimed(bytes BLOB)")
        db.execute("INSERT INTO reclaimed VALUES(zeroblob(2097152))")
        db.commit()
        db.execute("DROP TABLE reclaimed")
        db.execute("INSERT INTO attempts(id,payload,phase) VALUES('old','{}','historical')")
        for n in range(203):
            aid = f"synced-{n}"
            db.execute("INSERT INTO attempts(id,payload,phase) VALUES(?,'{}','synced')", (aid,))
            db.execute("INSERT INTO events VALUES(?,1,'status','{}')", (aid,))
            db.execute("INSERT INTO inputs VALUES(?,'sample','done')", (aid,))
        for aid in ("finished", "lost", "sent"):
            db.execute("INSERT INTO attempts(id,payload,phase) VALUES(?,?,'running')", (aid, json.dumps(dict(id=aid))))
        db.commit()
    before = path.stat().st_size
    old = json.dumps(dict(op="events", ack=0, data=[dict(seq=1, kind="status", payload={})])) + "\n"
    (state / "old.outbox").write_text(old)
    done = dict(outcome="completed", text="saved during assignment read", last_seq=0)
    with running(root) as proc:
        wait_for(hub.startup.is_set, proc)
        assert in_flight(state) == 3
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE attempts SET phase='uploading',completion=? WHERE id='finished'", (json.dumps(done),))
            db.execute("UPDATE attempts SET phase='synced' WHERE id='sent'")
            db.commit()
        assert in_flight(state) == 1
        hub.resume.set()
        wait_for(lambda: select(state, "SELECT count(*) FROM attempts WHERE phase='synced'") == [(200,)]
                 and len(hub.completed) == 2, proc)
    assert path.stat().st_size * 2 < before
    assert (state / "sent.outbox.retired").exists() and not (state / "sent.outbox").exists()
    assert (state / "old.outbox.retired").read_text() == old
    assert set(hub.completed) == {"finished", "lost"} and hub.completed["finished"] == [done]
    assert hub.completed["lost"][0]["outcome"] == "interrupted"
    assert select(state, "SELECT id FROM attempts WHERE phase='historical'") == [("old",)]
    assert select(state, "SELECT count(*) FROM events") == [(197,)]
    assert select(state, "SELECT count(*) FROM inputs") == [(197,)]
    assert not hub.launches and not (root / "starts").exists()
    # A later pruning pass can remove the SQL receipt. Its superseded
    # journal must never then be mistaken for a new interrupted attempt.
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM attempts WHERE id='sent'")
        db.commit()
    hub.startup.clear()
    with running(root) as proc:
        wait_for(hub.startup.is_set, proc)
        assert not select(state, "SELECT phase FROM attempts WHERE id='sent'")
        assert in_flight(state) == 0
    assert set(hub.completed) == {"finished", "lost"}


def legacy_wire(root, hub):
    import sqlite_bridge
    state = root / "state-test"
    state.mkdir(mode=0o700)
    assert sqlite_bridge.action(root, dict(directory="state-test", statements=[["schema", []]])) == {"rows": []}
    hub.claimed = True
    hub.retries = []
    kinds = [("delta", "synthetic text"), ("turn_failed", dict(error="synthetic failure")),
             ("turn_completed", dict(status="interrupted")), ("unpublished-private", dict(local="synthetic-only"))]
    with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
        for aid in ("old-wire", "gap", "refused"):
            local = dict(last_seq=len(kinds), outcome="interrupted", thread_id="fixture", error="local", limited=None)
            db.execute("INSERT INTO attempts(id,payload,phase,completion) VALUES(?,'{}','uploading',?)",
                       (aid, json.dumps(local)))
            for i, (kind, value) in enumerate(kinds, 1):
                db.execute("INSERT INTO events VALUES(?,?,?,?)", (aid, i, kind, json.dumps(value)))
        db.commit()
    with running(root) as proc:
        wait_for(lambda: select(state, "SELECT count(*) FROM attempts WHERE phase IN ('historical','synced')") == [(3,)], proc)
    assert select(state, "SELECT id,phase,ack FROM attempts ORDER BY id") == [
        ("gap", "historical", 0), ("old-wire", "synced", 4), ("refused", "historical", 4)]
    assert len(hub.retries) == 2 and hub.retries[1] - hub.retries[0] >= .95
    sent = dict(last_seq=4, outcome="interrupted")
    assert hub.completed == {"old-wire": [sent, sent], "refused": [sent]}
    for rows in hub.rows.values():
        assert [row["kind"] for row in rows] == ["delta", "error", "diagnostic", "diagnostic"]
        assert rows[0]["payload"] == dict(text="synthetic text")
        assert rows[2]["payload"] == dict(interruption_complete=True)
        assert "synthetic-only" not in json.dumps(rows)
    saved, = select(state, "SELECT completion FROM attempts WHERE id='old-wire'")[0]
    assert json.loads(saved) == local
    original = select(state, "SELECT kind,payload FROM events WHERE attempt_id='old-wire' ORDER BY seq")
    assert [(kind, json.loads(payload)) for kind, payload in original] == kinds
    assert not hub.launches


def stalled_ack(root, hub):
    state = root / "state-test"
    for name in ("first", "allow_first", "control", "release_control"):
        setattr(hub, name, threading.Event())
    script = PI.replace("    delta('one')", """
    for i in range(5):
        delta(str(i))
    while not (home/'queue-tool').exists():
        time.sleep(.005)
    emit(type='tool_execution_start', toolName='fixture')
    """)
    (root / "fake/pi.py").write_text(script)
    hub.accept.set()
    interrupted = hub.stall == "stall-crash"
    with running(root) as proc:
        try:
            wait_for(hub.first.is_set, proc)
            (root / "queue-tool").touch()
            wait_for(lambda: select(state, "SELECT seq FROM events WHERE kind='tool'"), proc)
            # The queue and tool are committed. Withhold the previous answer
            # until an independent connection really owns the write lock.
            with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
                db.execute("BEGIN IMMEDIATE")
                old_ack = db.execute("SELECT ack FROM attempts WHERE id='active'").fetchone()[0]
                began = time.monotonic()
                hub.allow_first.set()
                assert hub.control.wait(.8), "control upload blocked behind previous SQL acknowledgement"
                assert 0 <= hub.arrived - began < .8
                assert select(state, "SELECT ack FROM attempts WHERE id='active'") == [(old_ack,)]
                if interrupted:
                    crash(proc, BINARY)
                    assert in_flight(state) == 1
                else:
                    time.sleep(max(0, 1.05 - (time.monotonic()-began)))
                    assert proc.poll() is None and in_flight(state) == 1
                db.rollback()
            if not interrupted:
                (root / "append").touch()
                wait_for(lambda: phase(state) == "synced", proc)
        finally:
            hub.allow_first.set()
            hub.release_control.set()
    if interrupted:
        with running(root) as proc:
            wait_for(lambda: phase(state) == "synced", proc)
    assert hub.launches == ["active"]
    events = [(key, body) for key, _, op, body in hub.transfers if op == "events"]
    controls = [(key, body) for key, body in events if any(e["kind"] == "tool" for e in body["events"])]
    assert len(controls) == (2 if interrupted else 1)
    assert controls[0] == controls[-1]
    stored = [dict(seq=seq, kind=kind, payload=json.loads(payload)) for seq, kind, payload in
              select(state, "SELECT seq,kind,payload FROM events WHERE attempt_id='active' ORDER BY seq")]
    assert hub.rows["active"] == stored
    assert select(state, "SELECT ack FROM attempts WHERE id='active'") == [(len(stored),)]
    result, = hub.completed["active"]
    assert result["last_seq"] == len(stored)
    assert result["outcome"] == ("interrupted" if interrupted else "completed")
    assert in_flight(state) == 0


def failed_drain(root, hub):
    state = root / "state-test"
    query = "SELECT seq,kind,payload FROM events WHERE attempt_id='active' ORDER BY seq"
    hub.accept.set()
    with running(root) as proc:
        wait_for(lambda: any(r["kind"] == "delta" for r in hub.rows.get("active", [])), proc)
        prefix = select(state, query)
        assert [json.loads(raw)["text"] for _, kind, raw in prefix if kind == "delta"] == ["one"]
        with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
            db.execute("CREATE TRIGGER fixture_refusal BEFORE INSERT ON events WHEN NEW.kind='delta' "
                       "BEGIN SELECT RAISE(ABORT,'simulated write failure'); END")
        (root / "append").touch()
        assert proc.wait(timeout=12) != 0
        assert select(state, query) == prefix and phase(state) == "running"
        assert in_flight(state) == 1 and not hub.completed
        with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
            db.execute("DROP TRIGGER fixture_refusal")
    # The transaction failed after the file journal was synced. Restart must
    # restore the missing batch before sealing an interrupted result.
    with running(root) as proc:
        wait_for(lambda: phase(state) == "synced", proc)
    rows = select(state, query)
    assert rows[:len(prefix)] == prefix
    assert [json.loads(raw)["text"] for _, kind, raw in rows if kind == "delta"] == ["one", "two"]
    unique = {}
    for event in hub.rows["active"]:
        assert unique.setdefault(event["seq"], event) == event
    assert [dict(seq=n, kind=k, payload=json.loads(p)) for n, k, p in rows] == list(unique.values())
    result, = hub.completed["active"]
    assert result["outcome"] == "interrupted" and result["last_seq"] == len(rows)
    assert in_flight(state) == 0 and hub.launches == ["active"]
    assert (root / "starts").read_text().count("started") == 1


def slow_inputs(root, hub):
    hub.read_started, hub.read_finished, hub.first_text = (threading.Event() for _ in range(3))
    script = PI.replace("    delta('one')", """
    while not (home/'received-input-request').exists():
        time.sleep(.005)
    time.sleep(.3)
    (home/'emitted').write_text(str(time.monotonic()))
    delta('one')
    while not (home/'first-received').exists():
        time.sleep(.005)
    delta(' by itself')
    """)
    (root / "fake/pi.py").write_text(script)
    hub.accept.set()
    with running(root) as proc:
        wait_for(hub.read_started.is_set, proc)
        (root / "received-input-request").touch()
        wait_for(hub.first_text.is_set, proc)
        emitted = float((root / "emitted").read_text())
        assert not hub.read_finished.is_set()
        assert 0 <= hub.first_text_at - emitted < 1
        (root / "first-received").touch()
        # No following frame, response or terminal event wakes the collector.
        wait_for(lambda: len(select(root / "state-test",
                  "SELECT seq FROM events WHERE kind='delta'")) == 2, proc, 1)
        assert not hub.read_finished.is_set()
        wait_for(hub.read_finished.is_set, proc)
        (root / "append").touch()
        wait_for(lambda: phase(root / "state-test") == "synced", proc)
    assert hub.launches == ["active"]
    assert [r["payload"]["text"] for r in hub.rows["active"] if r["kind"] == "delta"] == [
        "one", " by itself", "two"]
    assert hub.completed["active"][0]["outcome"] == "completed"


def session_changes(root, hub):
    import sqlite_bridge
    state = root / "state-test"
    state.mkdir(mode=0o700)
    # Pi confirms a newly allocated thread before its first output.
    script = PI.replace("    delta('one')",
                        "    emit(type='session', id=sys.argv[sys.argv.index('--session-id')+1])\n    delta('one')")
    (root / "fake/pi.py").write_text(script)
    assert sqlite_bridge.action(root, dict(directory="state-test", statements=[["schema", []]])) == {"rows": []}
    def scoped(profile):
        return "scoped:" + json.dumps(["pi", "pi", profile, "", "bot", "side"], separators=(",", ":"))

    with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
        db.executemany("INSERT INTO sessions VALUES(?,?,?,?)", [
            ("pi", "bot", "pi", "original"), ("pi", "bot", "codex", "alternate"),
            ("pi", "bot#side:small", "claude", "legacy-side"),
            ("pi", scoped(""), "pi", "scoped-side"),
            ("pi", scoped("separate"), "pi", "protected"),
            ("pi", "task:separate", "pi", "task"),
            ("other", "bot", "pi", "another-bot"),
            ("pi", "conversation:room", "pi", "old-room"),
            ("pi", "conversation:room#side:small", "codex", "room-side"),
            ("pi", "conversation:room2", "pi", "neighbor"),
        ])
        db.execute("INSERT INTO session_epochs VALUES(?,?,?,?)", ("pi", "\0computer", "conversation:room", 0))
        db.commit()
    (root / "append").touch()
    previous = None
    for n in (1, 2, 3):
        aid = f"epoch-{n}"
        job = dict(id=aid, bot="pi", prompt="synthetic", config=dict(runtime="pi"), lease_seconds=90)
        if n == 3:
            job.update(conversation=dict(id="room"), session_fence=2, session_epoch=0)
            job["config"]["session"] = "task"
        else:
            job["bot_session_epoch"] = 1
        hub.session_job = job
        hub.claimed = False
        hub.starting.clear()
        hub.accept.clear()
        with running(root) as proc:
            wait_for(hub.starting.is_set, proc)
            # Observe deletion before the first provider can save a new
            # thread. Every runtime and only this exact room are affected.
            remaining = {t for t, in select(state, "SELECT thread FROM sessions")}
            assert {"protected", "neighbor", "task", "another-bot"} <= remaining
            assert not {"original", "alternate", "legacy-side", "scoped-side"} & remaining
            if n == 1:
                assert {"old-room", "room-side"} <= remaining
                assert hub.thread and hub.thread != "original"
            elif n == 2:
                assert previous and hub.thread == previous
            else:
                assert not {"old-room", "room-side"} & remaining
                assert previous in remaining
                assert select(state, "SELECT epoch FROM session_epochs WHERE session='conversation:room' AND epoch=2") == [(2,)]
            hub.accept.set()
            wait_for(lambda: select(state, "SELECT count(*) FROM attempts WHERE phase='synced'") == [(n,)], proc)
            assert hub.completed[aid][0]["outcome"] == "completed"
        if n == 1:
            previous, = select(state, "SELECT thread FROM sessions WHERE bot='pi' AND conversation='bot'")[0]
    assert select(state, "SELECT epoch FROM session_epochs WHERE session='bot' AND bot='pi' AND conversation_id=''") == [(1,)]


def queued_recovery(root, hub):
    import sqlite_bridge
    state = root / "state-test"
    state.mkdir(mode=0o700)
    assert sqlite_bridge.action(root, dict(directory="state-test", statements=[["schema", []]])) == {"rows": []}
    hub.claimed = True
    hub.received, hub.disconnect = threading.Event(), threading.Event()
    rows = [dict(seq=i, kind="delta", payload=dict(text=f"synthetic delta {i}")) for i in range(1, 3001)]
    done = dict(outcome="completed", text="synthetic result", last_seq=len(rows))
    with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
        db.execute("INSERT INTO attempts(id,payload,phase,completion) VALUES('pressure','{}','uploading',?)",
                   (json.dumps(done),))
        db.executemany("INSERT INTO events VALUES('pressure',?,?,?)",
                       [(e["seq"], e["kind"], json.dumps(e["payload"])) for e in rows])
        db.commit()
    try:
        with running(root) as proc:
            wait_for(hub.received.is_set, proc, 25)
            assert not hub.completed and len(hub.rows["pressure"]) == 1300
            assert select(state, "SELECT ack FROM attempts") == [(0,)]
            crash(proc, BINARY)
    finally:
        hub.disconnect.set()
    hub.startup.clear()
    hub.resume.clear()
    with running(root) as proc:
        wait_for(hub.startup.is_set, proc, 25)
        assert select(state, "SELECT ack FROM attempts") == [(1300,)]
        hub.resume.set()
        wait_for(lambda: select(state, "SELECT phase FROM attempts") == [("synced",)], proc, 25)
    requests = [(key, body) for key, _, op, body in hub.transfers if op == "events"]
    assert len(requests) == 31 and requests[13] == requests[14]
    assert all(len(body["events"]) == 100 for _, body in requests)
    assert hub.rows["pressure"] == rows and hub.completed["pressure"] == [done]
    assert select(state, "SELECT ack FROM attempts") == [(len(rows),)]
    assert not hub.launches and not (root / "starts").exists()


def conditional_prune(root, hub):
    import sqlite_bridge
    hub.claimed = True
    state = root / "state-test"
    state.mkdir(mode=0o700)
    assert sqlite_bridge.action(root, dict(directory="state-test", statements=[["schema", []]])) == {"rows": []}
    done = dict(outcome="completed", text="saved", last_seq=0)
    with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
        for key in ("active", "replacement", "remove"):
            db.execute("INSERT INTO attempts(id,payload,phase) VALUES(?,'{}','synced')", (key,))
            db.execute("INSERT INTO events VALUES(?,1,'status','{}')", (key,))
            db.execute("INSERT INTO inputs VALUES(?,'old','done')", (key,))
        db.executemany("INSERT INTO attempts(id,payload,phase) VALUES(?,'{}','synced')",
                       [(f"recent-{n}",) for n in range(200)])
        db.execute("INSERT INTO attempts(id,payload,phase,completion) VALUES('trigger','{}','uploading',?)",
                   (json.dumps(done),))
        db.commit()
    with running(root, Path(__file__).with_name("interleave.py")) as proc:
        wait_for(lambda: (root / "selected").exists() and
                 not select(state, "SELECT 1 FROM attempts WHERE id='remove'"), proc)
        assert in_flight(state) == 1
    assert select(state, "SELECT id,phase FROM attempts WHERE id IN ('replacement','active') ORDER BY id") == [
        ("active", "running"), ("replacement", "synced")]
    assert select(state, "SELECT attempt_id,payload FROM events ORDER BY attempt_id") == [
        ("active", "{}"), ("replacement", '{"text":"new"}')]
    assert select(state, "SELECT attempt_id,message_id FROM inputs ORDER BY attempt_id") == [
        ("active", "old"), ("replacement", "new")]
    assert hub.completed == dict(trigger=[done]) and not hub.launches


def validate_recovery(root, hub):
    """Invalid late pages and completions must not commit a partial repair."""
    import sqlite_bridge
    state = root / "state-test"
    state.mkdir(mode=0o700)
    assert sqlite_bridge.action(root, dict(directory="state-test", statements=[["schema", []]])) == {"rows": []}
    hub.claimed = True
    rows = [dict(seq=i, kind="delta", payload=dict(text=f"row {i}")) for i in range(1, 258)]
    result = dict(outcome="completed", text="saved before restart", last_seq=len(rows))

    def record(op, data, ack=0):
        return json.dumps(dict(op=op, data=data, ack=ack)).encode() + b"\n"

    def update(sql, params=()):
        with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
            db.execute(sql, params)
            db.commit()

    def seed(aid, events, phase, completion, ack):
        with contextlib.closing(sqlite3.connect(state / "runner.sqlite")) as db:
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)", (aid, "{}", phase, completion, ack))
            db.executemany("INSERT INTO events VALUES(?,?,?,?)",
                           [(aid, e["seq"], e["kind"], json.dumps(e["payload"])) for e in events])
            db.commit()

    journal = state / "repair.outbox"
    prefix = record("events", rows[:3])
    journal.write_bytes(prefix)
    seed("repair", rows, "uploading", json.dumps(result), 213)

    def refused(expected=prefix):
        before = select(state, "SELECT phase,ack,completion FROM attempts")
        with running(root) as proc:
            assert proc.wait(timeout=10) == 1
        assert journal.read_bytes() == expected
        assert before == select(state, "SELECT phase,ack,completion FROM attempts")
        assert not hub.startup.is_set() and not hub.transfers and not hub.launches

    update("INSERT INTO events VALUES('repair',0,'delta','{}')")
    refused()
    update("DELETE FROM events WHERE seq=0")
    update("DELETE FROM events WHERE seq=201")
    refused()
    update("INSERT INTO events VALUES('repair',201,'delta','{')")
    refused()
    update("UPDATE events SET payload=? WHERE seq=201", (json.dumps(rows[200]["payload"]),))
    update("UPDATE attempts SET ack=258")
    refused()
    update("UPDATE attempts SET ack=213")
    reserved = prefix + record("sending", dict(last=1, through=3, cap=100, legacy=False))
    journal.write_bytes(reserved)
    refused(reserved)
    journal.write_bytes(prefix)
    for value in (None, "{", json.dumps(dict(result, last_seq=256)), json.dumps(dict(result, outcome="other"))):
        update("UPDATE attempts SET completion=?", (value,))
        refused()
    update("UPDATE attempts SET completion=?", (json.dumps(result),))
    orphan = state / "orphan.outbox"
    committed = record("checkpoint", None, -1)
    orphan.write_bytes(committed)
    refused()
    assert orphan.read_bytes() == committed
    orphan.unlink()

    # A trailing partial character is uncommitted. Once the SQL data is
    # consistent, the original journal alone needs its last record trimmed.
    journal.write_bytes(prefix + b'{"op":"events","data":"\xf0\x9f')
    seed("mirror", rows[:3], "running", None, 1)
    reverse = state / "mirror.outbox"
    reverse.write_bytes(b"".join(record("events", rows[i:i + 20]) for i in range(0, len(rows), 20)) +
                        record("completion", result, 220))
    hub.resume.clear()
    with running(root) as proc:
        wait_for(hub.startup.is_set, proc)
        assert select(state, "SELECT id,phase,ack FROM attempts ORDER BY id") == [
            ("mirror", "uploading", 220), ("repair", "uploading", 213)]
        assert select(state, "SELECT attempt_id,count(*) FROM events GROUP BY attempt_id ORDER BY attempt_id") == [
            ("mirror", len(rows)), ("repair", len(rows))]
        assert journal.read_bytes().startswith(prefix)
        records = [json.loads(line) for line in journal.read_bytes().splitlines()]
        assert [r["ack"] for r in records if r["op"] == "checkpoint"] == [103, 203, 213]
        assert [e for r in records if r["op"] == "events" for e in r["data"]] == rows
        assert records[-1]["op"] == "completion" and records[-1]["data"] == result
        hub.resume.set()
        wait_for(lambda: select(state, "SELECT count(*) FROM attempts WHERE phase='synced'") == [(2,)], proc)
    assert hub.rows == dict(repair=rows[213:], mirror=rows[220:])
    assert hub.completed == dict(repair=[result], mirror=[result])
    assert not hub.launches and not (root / "starts").exists()


def storage_guards(root):
    sys.path.insert(0, str(TESTS.parent))
    import sqlite_bridge
    state = root / "state-test"
    state.mkdir()
    schema = [["schema", []]]

    def run(statements, directory="state-test"):
        return sqlite_bridge.action(root, dict(directory=directory, statements=statements))

    assert "error" in run(schema, "state-test/../state-test")
    (root / "state-link").symlink_to(state)
    assert "error" in run(schema, "state-link")
    link = state / "runner.sqlite"
    link.symlink_to(root / "missing")
    assert "error" in run(schema) and not (root / "missing").exists()
    link.unlink()
    assert run(schema) == {"rows": []}
    assert "error" in run([["compact", [1]]])
    assert "error" in run([["space", []], ["compact", []]])
    assert "error" in run([["unknown", []]])
    event = ["append", ["attempt", 1, "delta", "{}"]]
    assert "error" in run([event, event])
    assert select(state, "SELECT count(*) FROM events") == [(0,)]
    with contextlib.closing(sqlite_bridge.Writer()) as connection:
        def write(ops, directory="state-test"):
            return sqlite_bridge.action(root, dict(directory=directory, statements=ops), connection)
        def full():
            # synchronous belongs to the writer connection, not the database file.
            assert connection.db.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert write(schema) == {"rows": []}
        full()
        # Let schema creation settle before changing metadata on a warm writer.
        assert "rows" in write([["space", []]])
        assert "rows" in write([["space", []]])
        other_link = root / "wal-alias"
        other_link.hardlink_to(state / "runner.sqlite-wal")
        try:
            assert "error" in write([["space", []]])
        finally:
            other_link.unlink()
        assert "rows" in write([["space", []]])
        alias = state / "runner.sqlite-journal"
        alias.symlink_to(root / "missing")
        try:
            assert "error" in write([["space", []]])
        finally:
            alias.unlink()
        assert write([["insert", ["attempt", "{}", "running"]]]) == {"rows": []}
        assert "error" in write([event, ["append", ["attempt", 2, "delta", "{}"], "extra"]])
        assert "error" in write([event, event])
        assert select(state, "SELECT count(*) FROM events") == [(0,)]
        assert write([event]) == {"rows": []}
        assert select(state, "SELECT count(*) FROM events") == [(1,)]
        assert write([["append", ["attempt", 2, "delta", "{}"]]]) == {"rows": []}
        full()
        assert write([["ack", [1, "attempt"]]]) == {"rows": []}
        full()
        assert write([["finish", ["{}", "uploading", "attempt"]]]) == {"rows": []}
        full()
        assert select(state, "SELECT ack,completion FROM attempts") == [(1, "{}")]
        completion = '{"outcome":"completed","last_seq":2}'
        assert write([["finish", [completion, "uploading", "attempt"]],
                      ["ack", [2, "attempt"]]]) == {"rows": []}
        full()
        assert write([["ack", [2, "attempt"]]]) == {"rows": []}
        full()
        assert write([["phase", ["synced", "attempt"]]]) == {"rows": []}
        full()
        assert select(state, "SELECT ack,completion,phase FROM attempts") == [(2, completion, "synced")]
        first = write([["first-rows", ["attempt", 1]]])["rows"]
        second = write([["rows", ["attempt", 1, 1]]])["rows"]
        full()
        assert [r["seq"] for r in first + second] == [1, 2]
        plan = select(state, "EXPLAIN QUERY PLAN " + sqlite_bridge.SQL["rows"], ("attempt", 1, 1))
        assert any("seq>?" in query[-1].replace(" ", "") for query in plan)
        other = root / "state-new"
        other.mkdir()
        assert run(schema, "state-new") == {"rows": []}
        assert "error" in write([event], "state-new")
        assert select(other, "SELECT count(*) FROM events") == [(0,)]
    print("SQLite storage scope, durability parity and transactional rollback passed", flush=True)


def exercise(root, hub, case):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="test", synthetic_renew_ms=250,
                  token="synthetic", projects_dir="projects")
    (root / "runner.json").write_text(json.dumps(config))
    hub.claimed, hub.launches, hub.rows, hub.completed = False, [], {}, {}
    hub.transfers = []
    hub.session_job = None
    hub.slow_inputs = case == "slow-inputs"
    hub.stall = case if case in ("stall", "stall-crash") else None
    hub.features = dict(run_timings=case in ("complete", "loss"), run_timings_turn=case == "complete")
    hub.starting, hub.accept = threading.Event(), threading.Event()
    hub.lose, hub.lost = threading.Event(), threading.Event()
    hub.startup, hub.resume = threading.Event(), threading.Event()
    hub.resume.set()
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    try:
        if case == "import":
            imported(root, hub)
        elif case == "refresh":
            retention_and_refresh(root, hub)
        elif case == "legacy-wire":
            legacy_wire(root, hub)
        elif hub.stall:
            stalled_ack(root, hub)
        elif hub.slow_inputs:
            slow_inputs(root, hub)
        elif case == "drain-failure":
            failed_drain(root, hub)
        elif case == "sessions":
            session_changes(root, hub)
        elif case == "pressure":
            queued_recovery(root, hub)
        elif case == "repair":
            validate_recovery(root, hub)
        elif case == "prune":
            conditional_prune(root, hub)
        else:
            active(root, hub, case)
        wire_checks(hub)
        print("SQLite pinned updater reader and attempt state passed", case, flush=True)
    finally:
        hub.resume.set()
        hub.accept.set()
        hub.shutdown()


sqlite_release()
record_call(artifacts.exercise, BINARY)
record_call(drive.exercise, BINARY, wire_checks)
for mode in ("live", "goal", "inputs"):
    record_call(steps.exercise, BINARY, mode, variant=mode)
for mode in ("late", "queue", "loss", "prior", "zero", "timeout", "busy", "goals", "drain"):
    record_call(stops.exercise, BINARY, mode, variant=mode)
with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temporary:
    storage_guards(Path(temporary))

for scenario in ("complete", "crash", "import", "loss", "refresh", "legacy-wire", "stall", "stall-crash",
                 "sessions", "aborted", "pressure", "repair", "prune", "slow-inputs", "drain-failure"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temporary:
        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
            exercise(Path(temporary), server, scenario)
