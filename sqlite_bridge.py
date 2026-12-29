"""Bound SQLite statements for the disposable Linux harness. No arbitrary SQL."""
from contextlib import closing, nullcontext
import errno
import os
from pathlib import Path
import re
import sqlite3
import stat


# Same storage layout as the pinned state format. Initialization is additive.
TABLES = {
    "attempts": "id TEXT PRIMARY KEY,payload TEXT NOT NULL,phase TEXT NOT NULL,completion TEXT,ack INTEGER NOT NULL DEFAULT 0",
    "events": "attempt_id TEXT NOT NULL,seq INTEGER NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(attempt_id,seq)",
    "inputs": "attempt_id TEXT NOT NULL,message_id TEXT NOT NULL,phase TEXT NOT NULL,PRIMARY KEY(attempt_id,message_id)",
    "attempt_stderr": "attempt_id TEXT PRIMARY KEY,tail TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1,uploaded INTEGER NOT NULL DEFAULT 0,updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
    "attempt_failed_tools": "attempt_id TEXT NOT NULL,item_id TEXT NOT NULL,detail TEXT NOT NULL,uploaded INTEGER NOT NULL DEFAULT 0,updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(attempt_id,item_id)",
    "sessions": "bot TEXT NOT NULL,conversation TEXT NOT NULL,runtime TEXT NOT NULL,thread TEXT NOT NULL,PRIMARY KEY(bot,conversation,runtime)",
    "session_epochs": "bot TEXT NOT NULL,conversation_id TEXT NOT NULL,session TEXT NOT NULL,epoch INTEGER NOT NULL,PRIMARY KEY(bot,conversation_id,session)",
    "session_cursors": "thread TEXT PRIMARY KEY,message TEXT NOT NULL",
    "session_repo_rules": "thread TEXT PRIMARY KEY,digest TEXT NOT NULL",
    "session_sizes": "thread TEXT PRIMARY KEY,turns INTEGER NOT NULL,last_input INTEGER NOT NULL",
    "left_out_reported": "bot TEXT NOT NULL,path TEXT NOT NULL,stamp TEXT NOT NULL,PRIMARY KEY(bot,path)",
    "import_cursors": "source TEXT PRIMARY KEY,cursor TEXT NOT NULL",
    "imports": "source TEXT NOT NULL,external_id TEXT NOT NULL,phase TEXT NOT NULL,meeting_id TEXT,PRIMARY KEY(source,external_id)",
    "close_transcript_pending": "resource_type TEXT NOT NULL,external_id TEXT NOT NULL,created TEXT NOT NULL,last_checked TEXT NOT NULL,PRIMARY KEY(resource_type,external_id)",
}
FILE_TABLES = {
    "file_outbox": ("key TEXT PRIMARY KEY,bot TEXT NOT NULL,attempt_id TEXT NOT NULL,root TEXT NOT NULL,"
                    "rel TEXT NOT NULL,digest TEXT NOT NULL,commit_sha TEXT NOT NULL DEFAULT '',"
                    "phase TEXT NOT NULL DEFAULT 'pending',tries INTEGER NOT NULL DEFAULT 0,"
                    "error TEXT NOT NULL DEFAULT '',created REAL NOT NULL"),
    "file_published": "bot TEXT NOT NULL,rel TEXT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(bot,rel)",
    "file_times": "key TEXT PRIMARY KEY,modified REAL NOT NULL",
    "file_dated": "bot TEXT NOT NULL,rel TEXT NOT NULL,PRIMARY KEY(bot,rel)",
    "file_refused": "bot TEXT NOT NULL,rel TEXT NOT NULL,reason TEXT NOT NULL,PRIMARY KEY(bot,rel,reason)",
}
SQL = {
    "file-present": "SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_outbox'",
    "file-refuse": "INSERT OR IGNORE INTO file_refused(bot,rel,reason) VALUES(?,?,?)",
    "file-new": "SELECT changes() AS inserted",
    "file-clear": "DELETE FROM file_refused WHERE bot=? AND rel=?",
    "file-seen": ("SELECT 1 FROM file_published p JOIN file_dated d USING(bot,rel) "
                  "WHERE p.bot=? AND p.rel=? AND p.digest=? UNION SELECT 1 FROM file_outbox WHERE key=?"),
    "file-queued": ("SELECT o.key,o.bot,o.attempt_id AS attempt,o.root,o.rel AS path,o.digest,"
                    "o.commit_sha,o.tries,CAST(coalesce(t.modified,0) AS INTEGER) AS modified,"
                    "CAST(round(coalesce(t.modified,0)*1000) AS INTEGER) AS modified_ms "
                    "FROM file_outbox o LEFT JOIN file_times t USING(key) "
                    "WHERE o.phase='pending' ORDER BY o.created,o.rowid LIMIT 2001"),
    "file-add": ("INSERT OR IGNORE INTO file_outbox(key,bot,attempt_id,root,rel,digest,commit_sha,created) "
                 "VALUES(?,?,?,?,?,?,?,?)"),
    "file-time": "INSERT OR IGNORE INTO file_times(key,modified) VALUES(?,?)",
    "file-phase": ("UPDATE file_outbox SET phase=?1,tries=max(tries,?2),"
                   "error=CASE WHEN ?1='pending' AND tries>=?2 THEN error ELSE ?3 END "
                   "WHERE key=?4 AND bot=?5 AND rel=?6 AND digest=?7 AND phase='pending'"),
    "file-replaced": "UPDATE file_outbox SET phase='stale',error='superseded' WHERE key=? AND phase='pending'",
    "file-published": "INSERT OR REPLACE INTO file_published(bot,rel,digest) VALUES(?,?,?)",
    "file-dated": "INSERT OR IGNORE INTO file_dated(bot,rel) VALUES(?,?)",
    "stderr-store": ("INSERT INTO attempt_stderr(attempt_id,tail) VALUES(?,?) "
                     "ON CONFLICT(attempt_id) DO UPDATE SET revision=revision+1,tail=excluded.tail,"
                     "updated=CURRENT_TIMESTAMP WHERE attempt_stderr.tail!=excluded.tail"),
    "stderr-pending": "SELECT attempt_id,tail,revision FROM attempt_stderr WHERE revision>uploaded ORDER BY updated,attempt_id LIMIT 100",
    "stderr-sent": "UPDATE attempt_stderr SET uploaded=max(uploaded,?) WHERE attempt_id=?",
    "stderr-prune": "DELETE FROM attempt_stderr WHERE updated<datetime('now','-7 days')",
    "failed-store": ("INSERT INTO attempt_failed_tools(attempt_id,item_id,detail) VALUES(?,?,?) "
                     "ON CONFLICT(attempt_id,item_id) DO UPDATE SET uploaded=0,detail=excluded.detail,"
                     "updated=CURRENT_TIMESTAMP"),
    "failed-pending": "SELECT attempt_id,item_id,detail FROM attempt_failed_tools WHERE uploaded=0 ORDER BY attempt_id,rowid LIMIT 200",
    "failed-sent": "UPDATE attempt_failed_tools SET uploaded=1 WHERE attempt_id=? AND item_id=? AND detail=?",
    "failed-limit": ("DELETE FROM attempt_failed_tools WHERE attempt_id=? AND rowid NOT IN "
                     "(SELECT rowid FROM attempt_failed_tools WHERE attempt_id=? ORDER BY rowid DESC LIMIT ?)"),
    "failed-prune": "DELETE FROM attempt_failed_tools WHERE updated<datetime('now','-7 days')",
    "insert": "INSERT OR IGNORE INTO attempts(id,payload,phase) VALUES(?,?,?)",
    "open": "SELECT id,phase,completion,ack FROM attempts WHERE phase NOT IN ('synced','historical') ORDER BY rowid",
    "current": "SELECT id,phase,completion,ack FROM attempts WHERE id=?",
    "space": "SELECT page_count AS pages,freelist_count AS free FROM pragma_page_count,pragma_freelist_count",
    "attempt": "SELECT phase,payload FROM attempts WHERE id=?",
    "phase": "UPDATE attempts SET phase=? WHERE id=?",
    "finish": "UPDATE attempts SET completion=?,phase=? WHERE id=?",
    "ack": "UPDATE attempts SET ack=max(ack,?) WHERE id=?",
    "first-rows": "SELECT seq,kind,payload FROM events WHERE attempt_id=? ORDER BY seq LIMIT ?",
    "rows": "SELECT seq,kind,payload FROM events WHERE attempt_id=? AND seq>? ORDER BY seq LIMIT ?",
    "append": "INSERT INTO events(attempt_id,seq,kind,payload) VALUES(?,?,?,?)",
    "old": "SELECT id,rowid AS position FROM attempts WHERE phase=? AND rowid<=(SELECT max(rowid) FROM attempts)-? ORDER BY rowid LIMIT ?",
    "drop-events": ("DELETE FROM events WHERE attempt_id=?1 AND EXISTS("
                    "SELECT 1 FROM attempts WHERE id=?1 AND rowid=?2 AND phase=?3)"),
    "drop-inputs": ("DELETE FROM inputs WHERE attempt_id=?1 AND EXISTS("
                    "SELECT 1 FROM attempts WHERE id=?1 AND rowid=?2 AND phase=?3)"),
    "drop-attempt": "DELETE FROM attempts WHERE id=? AND rowid=? AND phase=?",
    "input-set": "INSERT OR REPLACE INTO inputs(attempt_id,message_id,phase) VALUES(?,?,?)",
    "input-get": "SELECT message_id,phase FROM inputs WHERE attempt_id=?",
    "session-set": "INSERT OR REPLACE INTO sessions(bot,conversation,runtime,thread) VALUES(?,?,?,?)",
    "session-get": "SELECT thread FROM sessions WHERE bot=? AND conversation=? AND runtime=?",
    "session-scopes": "SELECT DISTINCT conversation FROM sessions WHERE bot=? AND substr(conversation,1,7)='scoped:'",
    "session-clear": "DELETE FROM sessions WHERE bot=?1 AND (conversation=?2 OR substr(conversation,1,length(?3))=?3)",
    "rules-set": "INSERT OR REPLACE INTO session_repo_rules(thread,digest) VALUES(?,?)",
    "rules-get": "SELECT digest FROM session_repo_rules WHERE thread=?",
    "epoch-set": "INSERT OR REPLACE INTO session_epochs(bot,conversation_id,session,epoch) VALUES(?,?,?,?)",
    "epoch-get": "SELECT epoch FROM session_epochs WHERE bot=? AND conversation_id=? AND session=?",
    "cursor-set": "INSERT OR REPLACE INTO session_cursors(thread,message) VALUES(?,?)",
    "cursor-get": "SELECT message FROM session_cursors WHERE thread=?",
    "cursor": "SELECT cursor FROM import_cursors WHERE source=?",
    "set-cursor": "INSERT OR REPLACE INTO import_cursors(source,cursor) VALUES(?,?)",
    "import": "SELECT phase,meeting_id FROM imports WHERE source=? AND external_id=?",
    "set-import": "INSERT OR REPLACE INTO imports(source,external_id,phase,meeting_id) VALUES(?,?,?,?)",
    "set-import-phase": "INSERT INTO imports(source,external_id,phase) VALUES(?,?,?) ON CONFLICT(source,external_id) DO UPDATE SET phase=excluded.phase",
    "close": "SELECT * FROM close_transcript_pending WHERE resource_type=? AND external_id=?",
    "page": "SELECT * FROM close_transcript_pending ORDER BY last_checked LIMIT ?",
    "drop-close": "DELETE FROM close_transcript_pending WHERE resource_type=? AND external_id=?",
    "set-close": "INSERT INTO close_transcript_pending(resource_type,external_id,created,last_checked) VALUES(?,?,?,?) ON CONFLICT(resource_type,external_id) DO UPDATE SET last_checked=excluded.last_checked",
}


_TMP_REAL = Path("/tmp").resolve()
_UID = os.getuid()
_DIR_RE = re.compile(r"state-[a-zA-Z0-9._-]{1,220}")
_SELECT_OPS = frozenset(k for k, v in SQL.items() if v.startswith("SELECT "))
_SIDECARS = ("-shm", "-wal", "-journal")


def database(root, directory, expected=None):
    if (root.parent != _TMP_REAL
            or not root.name.startswith("runner-rattle-")
            or not _DIR_RE.fullmatch(directory)):
        raise ValueError
    # The root is one direct child of canonical /tmp. Check the leaf itself.
    root_info = root.lstat()
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != _UID or root_info.st_mode & 0o077:
        raise ValueError
    folder = root / directory
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != _UID:
        raise ValueError
    if info.st_mode & 0o777 != 0o700:
        folder.chmod(0o700)
    for suffix in ("", *_SIDECARS):
        path = folder / ("runner.sqlite" + suffix)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not suffix and expected is not None:
                raise ValueError("registration missing")
            continue
        if not suffix and expected is not None and not os.path.samestat(info, expected):
            raise ValueError("registration changed")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != _UID:
            raise ValueError
        if info.st_mode & 0o777 != 0o600:
            path.chmod(0o600)
    return folder / "runner.sqlite"


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    try:
        path.chmod(0o600)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        # Match the pinned writer for every transaction, including acknowledgments.
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA temp_store=MEMORY")
        return db
    except Exception:
        db.close()
        raise


def watch_registration(root, path):
    """Invalidate cached checks on Linux metadata changes. Fall back to full checks."""
    fd = -1
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        add = libc.inotify_add_watch
        add.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
        fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if fd < 0:
            return -1
        # inotify.h: ATTRIB, DELETE_SELF, MOVE_SELF, DONT_FOLLOW. Directory
        # watches also observe MOVED_FROM/TO, CREATE and DELETE of entries.
        metadata = 0x04 | 0x400 | 0x800 | 0x02000000
        for folder in (root, os.path.dirname(path)):
            if add(fd, os.fsencode(folder), metadata | 0x3c0) < 0:
                raise OSError
        # Watch the files themselves for hard links made in other directories.
        for suffix in _SIDECARS:
            if add(fd, os.fsencode(path + suffix), metadata) < 0:
                if ctypes.get_errno() != errno.ENOENT:
                    raise OSError
        return fd
    except (AttributeError, ImportError, OSError):
        if fd >= 0:
            os.close(fd)
        return -1


class Writer:
    """One registration, one connection. Each request still commits separately."""
    def __init__(self):
        self.db = None
        self.identity = None
        self.root = None
        self.directory = None
        self.watch = -1
        self.path = None

    def verify(self):
        if self.watch >= 0:
            try:
                # Any event, including queue overflow, invalidates the checks.
                os.read(self.watch, 4096)
            except BlockingIOError:
                info = os.lstat(self.path)
                if (not os.path.samestat(info, self.identity) or info.st_nlink != 1
                        or info.st_uid != _UID or stat.S_IMODE(info.st_mode) != 0o600):
                    raise ValueError("registration changed")
                return
            except OSError:
                pass
            os.close(self.watch)
            self.watch = -1
        # Arm before inspecting and cache only a successful inspection.
        watch = watch_registration(self.root, self.path)
        try:
            database(self.root, self.directory, self.identity)
        except Exception:
            if watch >= 0:
                os.close(watch)
            raise
        self.watch = watch

    def open_or_verify(self, root, directory):
        if self.db is not None:
            if root != self.root or directory != self.directory:
                raise ValueError("registration changed")
            self.verify()
            return nullcontext(self.db)
        path = database(root, directory)
        self.db = connect(path)
        self.identity = path.stat()
        self.root = root
        self.directory = directory
        self.path = str(path)
        self.verify()
        return nullcontext(self.db)

    def close(self):
        if self.watch >= 0:
            os.close(self.watch)
            self.watch = -1
        if self.db is not None:
            self.db.close()
            self.db = None
            self.identity = None
            self.root = None
            self.directory = None
            self.path = None


def action(root, req, writer=None):
    try:
        directory = req["directory"]
        ctx = writer.open_or_verify(root, directory) if writer else closing(connect(database(root, directory)))
        with ctx as db:
            statements = req["statements"]
            if not isinstance(statements, list) or not statements:
                raise ValueError
            if any(not isinstance(item, list) or len(item) != 2 or not isinstance(item[1], list)
                   for item in statements):
                raise ValueError
            if statements == [["compact", []]]:
                db.execute("VACUUM")
                return {"rows": []}
            if statements in ([["schema", []]], [["file-schema", []]]):
                files = statements[0][0] == "file-schema"
                if not files:
                    db.execute("PRAGMA journal_mode=WAL")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    for name, columns in (FILE_TABLES if files else TABLES).items():
                        db.execute(f"CREATE TABLE IF NOT EXISTS {name}({columns})")
                    if not files:
                        db.execute("CREATE INDEX IF NOT EXISTS attempts_unfinished ON attempts(1) "
                                   "WHERE phase NOT IN ('synced','historical')")
                return {"rows": []}
            with db:
                n = len(statements)
                i = 0
                cursor = None
                while i < n:
                    name, params = statements[i]
                    sql = SQL[name]
                    if name not in _SELECT_OPS and i + 1 < n and statements[i + 1][0] == name:
                        batch = [params]
                        j = i + 1
                        while j < n and statements[j][0] == name:
                            batch.append(statements[j][1])
                            j += 1
                        cursor = db.executemany(sql, batch)
                        i = j
                    else:
                        cursor = db.execute(sql, params)
                        i += 1
                rows = [dict(row) for row in cursor] if cursor and cursor.description else []
                return {"rows": rows}
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, OverflowError):
        return {"error": "SQLite storage operation failed"}


def acp_steps(root, req):
    """Read a private, disposable ACP snapshot with a fixed, read-only query."""
    try:
        home, session = req["directory"], req["session"]
        if (root.parent != Path("/tmp").resolve() or root.resolve() != root
                or not root.name.startswith("runner-rattle-") or root.stat().st_uid != os.getuid()
                or root.stat().st_mode & 0o077 or not re.fullmatch(r"state-[A-Za-z0-9._-]{1,220}", home)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session)):
            return {}
        directory = os.open(root / home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            meta = os.fstat(directory)
            if meta.st_uid != os.getuid() or meta.st_mode & 0o077:
                return {}
            try:
                descriptor = os.open("fixture-agy-" + session + ".db",
                                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            except FileNotFoundError:
                return {"cursor": 0}
        finally:
            os.close(directory)
        with os.fdopen(descriptor, "rb") as source:
            meta = os.fstat(source.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1
                    or meta.st_mode & 0o077 or not 0 < meta.st_size <= 1 << 20):
                return {}
            snapshot = source.read((1 << 20) + 1)
            if len(snapshot) != meta.st_size or os.fstat(source.fileno()).st_mtime_ns != meta.st_mtime_ns:
                return {}
        # The disposable database has no journal sidecars. Keep SQLite away
        # from the filesystem even if the provider replaces the file.
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(snapshot)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            schema = db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name='steps'").fetchone()
            if not schema:
                return {"cursor": 0}
            if not schema[0].upper().startswith("CREATE TABLE "):
                return {}
            if "cursor" not in req:
                row = db.execute("SELECT max(idx) FROM steps").fetchone()
                return {"cursor": 0 if row[0] is None else int(row[0]) + 1}
            after = req["cursor"]
            if type(after) is not int or after < 0:
                return {}
            kinds = [int(t) for t, in db.execute(
                "SELECT step_type FROM steps WHERE idx>=? ORDER BY idx DESC LIMIT 257", (after,))]
            if not kinds or len(kinds) > 256:
                return {}
            body, = db.execute(
                "SELECT substr(CAST(step_payload AS BLOB),1,16384) FROM steps WHERE idx>=? ORDER BY idx DESC LIMIT 1",
                (after,)).fetchone()
            return {"kinds": kinds, "payload": (body or b"").decode("utf-8", "replace")}
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, OverflowError):
        return {}
