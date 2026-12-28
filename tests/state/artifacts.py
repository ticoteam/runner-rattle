"""Start from only pinned-format file rows and recover through an interrupted POST."""
from contextlib import closing
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

from restart import Endpoint, crash


class Uploads(Endpoint):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        hub = self.server
        route = urlsplit(self.path)
        if route.path.endswith("/files/uploads"):
            hub.requests.append((self.headers["Idempotency-Key"], parse_qs(route.query), body))
            if len(hub.requests) == 1:
                hub.received.set()
                hub.answer.wait(20)
                self.close_connection = True
                return
        elif route.path.endswith("/files/dates"):
            hub.dated = True
        self.answer({})


def seed(db, checkout):
    db.execute("CREATE TABLE file_outbox(key TEXT PRIMARY KEY,bot TEXT NOT NULL,attempt_id TEXT NOT NULL,"
               "root TEXT NOT NULL,rel TEXT NOT NULL,digest TEXT NOT NULL,commit_sha TEXT NOT NULL DEFAULT '',"
               "phase TEXT NOT NULL DEFAULT 'pending',tries INTEGER NOT NULL DEFAULT 0,"
               "error TEXT NOT NULL DEFAULT '',created REAL NOT NULL)")
    db.execute("CREATE TABLE file_times(key TEXT PRIMARY KEY,modified REAL NOT NULL)")
    keys = []
    for path, content in (("reports/a + b.md", b"saved document"), ("reports/b.md", b"old edition")):
        digest = sha256(content).hexdigest()
        key = f'file:demo:{sha256(path.encode()).hexdigest()[:16]}:{digest[:32]}:t'
        keys.append(key)
        (checkout / path).write_bytes(content)
        db.execute("INSERT INTO file_outbox VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (key, "demo", "imported", str(checkout), path, digest, "e"*40, "pending",
                    7, "retry", 1758000000 + len(keys)))
        db.execute("INSERT INTO file_times VALUES(?,?)", (key, 1757000000.125))
    (checkout / "reports/b.md").write_text("later edition")
    return keys


def settled(proc, directory):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        assert proc.poll() is None
        with closing(sqlite3.connect(directory / "runner.sqlite")) as db:
            phases = db.execute("SELECT phase,tries FROM file_outbox ORDER BY created").fetchall()
            if phases == [("done", 7), ("stale", 7)]:
                assert db.execute("SELECT p.bot,p.rel FROM file_published p JOIN file_dated USING(bot,rel)"
                                  ).fetchall() == [("demo", "reports/a + b.md")]
                assert db.execute("SELECT DISTINCT modified FROM file_times").fetchall() == [(1757000000.125,)]
                return
        time.sleep(.04)
    raise AssertionError("SQL artifact queue did not settle")


def exercise(binary):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as scratch, \
            ThreadingHTTPServer(("127.0.0.1", 0), Uploads) as hub:
        root = Path(scratch)
        directory = root / "state-test"
        directory.mkdir(mode=0o700)
        checkout = root / "projects/bot-demo"
        (checkout / "reports").mkdir(parents=True)
        with closing(sqlite3.connect(directory / "runner.sqlite")) as db, db:
            key, _ = seed(db, checkout)
        config = dict(runner_id="test", token="synthetic", projects_dir="projects", synthetic_files=True,
                      url=f"http://127.0.0.1:{hub.server_port}")
        (root / "runner.json").write_text(json.dumps(config))
        hub.dated, hub.requests = False, []
        hub.received, hub.answer = threading.Event(), threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        launch = [sys.executable, Path(__file__).resolve().parents[2] / "supervisor.py",
                  "--root", root, "--binary", binary, "run"]
        worker = subprocess.Popen(launch, stdout=subprocess.DEVNULL)
        try:
            assert hub.received.wait(10)
            crash(worker, binary)
            hub.answer.set()
            with closing(sqlite3.connect(directory / "runner.sqlite")) as db:
                assert db.execute("SELECT phase,tries,error FROM file_outbox WHERE key=?", (key,)
                                  ).fetchone() == ("pending", 7, "retry")
            worker = subprocess.Popen(launch, stdout=subprocess.DEVNULL)
            settled(worker, directory)
            worker.terminate()
            assert worker.wait(timeout=10) == 0
            # Model a crash between the stage rename and its SQL commit.
            with closing(sqlite3.connect(directory / "runner.sqlite")) as db, db:
                db.execute("UPDATE file_outbox SET phase='pending' WHERE key=?", (key,))
                db.execute("DELETE FROM file_published")
                db.execute("DELETE FROM file_dated")
            worker = subprocess.Popen(launch, stdout=subprocess.DEVNULL)
            settled(worker, directory)
            query = dict(bot=["demo"], attempt=["imported"], name=["a + b.md"],
                         path=["reports/a + b.md"], modified=["1757000000.125"], commit=["e"*40])
            assert not hub.dated and hub.requests == [(key, query, b"saved document")] * 2
        finally:
            hub.answer.set()
            if worker.poll() is None:
                worker.terminate()
                worker.wait(timeout=10)
            hub.shutdown()
    print("SQLite file import, stable interrupted POST, changed bytes and restart repair passed", flush=True)
