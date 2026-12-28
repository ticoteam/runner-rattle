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
from restart import PI, Endpoint, crash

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


def reference_tables(reference):
    source = subprocess.check_output(["git", "-C", reference, "show",
                                      PIN + ":runner-rs/src/state.rs"], text=True)
    ddl = source.split("pub const SCHEMA: &str =", 1)[1].split('";', 1)[0]
    tables = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)\(", ddl)
    assert "attempts" in tables and "close_transcript_pending" in tables
    return sorted(tables)


def select(directory, sql):
    with contextlib.closing(sqlite3.connect((directory / "runner.sqlite").as_uri() + "?mode=ro",
                                           uri=True)) as db:
        return db.execute(sql).fetchall()


def phase(directory):
    return select(directory, "SELECT phase FROM attempts WHERE id='active'")[0][0]


class Hub(Endpoint):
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
            return self.answer(dict(turns_at_once=1))
        if path == "jobs/claim" and not hub.claimed:
            hub.claimed = True
            return self.answer(dict(attempt=dict(id="active", bot="pi", prompt="synthetic",
                                                 attempt_credential="synthetic-only",
                                                 config=dict(runtime="pi"), lease_seconds=90)))
        if path.startswith("attempts/"):
            _, aid, operation = path.split("/", 2)
            if operation == "started":
                hub.launches.append(aid)
                hub.starting.set()
                hub.accept.wait(8)
            if operation == "renew" and hub.lose.is_set():
                hub.lost.set()
                self.send_response(403)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if operation == "events":
                hub.rows.setdefault(aid, []).extend(body["events"])
                return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
            if operation == "complete":
                hub.completed.setdefault(aid, []).append(body)
        self.answer({})


def wait_for(condition, proc, timeout=12):
    until = time.monotonic() + timeout
    while not condition():
        assert proc.poll() is None, "runner exited early"
        assert time.monotonic() < until, "state transition timed out"
        time.sleep(.015)


@contextlib.contextmanager
def running(root):
    args = [sys.executable, TESTS.parent / "supervisor.py", "--root", root,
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
    ack, result = select(directory, "SELECT ack,completion FROM attempts")[0]
    assert result and json.loads(result) == completion and ack == completion["last_seq"]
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
    assert "error" in run([["unknown", []]])
    event = ["append", ["attempt", 1, "delta", "{}"]]
    assert "error" in run([event, event])
    assert select(state, "SELECT count(*) FROM events") == [(0,)]
    with contextlib.closing(sqlite_bridge.Writer()) as connection:
        def write(ops, directory="state-test"):
            return sqlite_bridge.action(root, dict(directory=directory, statements=ops), connection)
        assert write(schema) == {"rows": []}
        assert "error" in write([event, event])
        assert select(state, "SELECT count(*) FROM events") == [(0,)]
        assert write([event]) == {"rows": []}
        assert select(state, "SELECT count(*) FROM events") == [(1,)]
        other = root / "state-new"
        other.mkdir()
        assert run(schema, "state-new") == {"rows": []}
        assert "error" in write([event], "state-new")
        assert select(other, "SELECT count(*) FROM events") == [(0,)]
    print("SQLite storage scope and transactional rollback passed", flush=True)


def exercise(root, hub, case):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="test", synthetic_renew_ms=250,
                  token="synthetic", projects_dir="projects")
    (root / "runner.json").write_text(json.dumps(config))
    hub.claimed, hub.launches, hub.rows, hub.completed = False, [], {}, {}
    hub.starting, hub.accept = threading.Event(), threading.Event()
    hub.lose, hub.lost = threading.Event(), threading.Event()
    hub.startup, hub.resume = threading.Event(), threading.Event()
    hub.resume.set()
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    try:
        if case == "import":
            imported(root, hub)
        else:
            active(root, hub, case)
        print("SQLite pinned updater reader and attempt state passed", case, flush=True)
    finally:
        hub.resume.set()
        hub.accept.set()
        hub.shutdown()


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temporary:
    storage_guards(Path(temporary))

for scenario in ("complete", "crash", "import", "loss"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temporary:
        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
            exercise(Path(temporary), server, scenario)
