"""Crash the owned test executable while the hub withholds two committed replies."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
PI = """
import json, os, pathlib, sys, time
home = pathlib.Path(os.environ['HOME'])
with (home/'starts').open('a') as f:
    print('started', file=f)
for line in sys.stdin:
    if json.loads(line)['type'] != 'prompt':
        continue
    def emit(**obj):
        print(json.dumps(obj), flush=True)
    def delta(text):
        emit(type='message_update', assistantMessageEvent=dict(type='text_delta', delta=text))
    delta('one')
    while not (home/'append').exists():
        time.sleep(.01)
    delta('two')
    emit(type='message_end', message=dict(role='assistant', content='onetwo'))
    emit(type='agent_settled')
"""


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        path = self.path[8:]
        hub = self.server
        if path == "runners/heartbeat":
            return self.answer({"turns_at_once": 1})
        if path == "jobs/claim" and not hub.claimed:
            hub.claimed = True
            return self.answer(dict(attempt=dict(id="crash", bot="pi", prompt="synthetic",
                                                 config=dict(runtime="pi"), lease_seconds=90)))
        if path == "attempts/crash/started":
            hub.starts += 1
        if path in ("attempts/crash/events", "attempts/crash/complete"):
            kind = path.split("/")[-1]
            key = self.headers.get("Idempotency-Key")
            first = not hub.requests[kind]
            hub.requests[kind].append((key, raw))
            if first:
                hub.committed[kind].set()
                hub.release[kind].wait(30)
                self.close_connection = True
                return
            if kind == "events":
                return self.answer(dict(ack_seq=json.loads(raw)["events"][-1]["seq"]))
            self.answer({})
            hub.done.set()
            return
        self.answer({})


def crash(supervisor, binary):
    # Only the process started by this fixture, pinned by a Linux pidfd.
    children = Path(f"/proc/{supervisor.pid}/task/{supervisor.pid}/children").read_text().split()
    matches = []
    for p in children:
        try:
            if Path(f"/proc/{p}/exe").samefile(binary):
                matches.append(int(p))
        except (FileNotFoundError, ProcessLookupError):
            # The fake provider can be reaped while reading this list.
            continue
    pid, = matches
    fd = os.pidfd_open(pid)
    try:
        assert supervisor.poll() is None and Path(f"/proc/{pid}/exe").resolve() == binary
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        assert supervisor.wait(timeout=8) != 0
    finally:
        os.close(fd)


def exercise(root, hub, binary):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="test",
                  token="synthetic", projects_dir="projects")
    (root / "runner.json").write_text(json.dumps(config))
    hub.claimed, hub.starts = False, 0
    paths = ("events", "complete")
    hub.committed = {k: threading.Event() for k in paths}
    hub.release = {k: threading.Event() for k in paths}
    hub.requests = {k: [] for k in paths}
    hub.done = threading.Event()
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    cmd = [sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
           "--root", root, "--binary", binary, "run"]
    try:
        for path in (*paths, "done"):
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                if path == "done":
                    assert hub.done.wait(12), ("missing completion", proc.poll())
                    proc.terminate()
                    assert proc.wait(timeout=10) == 0
                    break
                assert hub.committed[path].wait(12), (path, proc.poll())
                if path == "events":
                    # The first POST may hold only the start event. Wait for
                    # the first fragment's durable boundary before releasing
                    # the next one, so they cannot share a provider drain.
                    database = root / "state-test" / "runner.sqlite"
                    until = time.monotonic() + 6
                    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                        while True:
                            prefix = [json.loads(raw)["text"] for raw, in db.execute(
                                "SELECT payload FROM events WHERE attempt_id='crash' AND kind='delta' ORDER BY seq")]
                            if prefix:
                                assert prefix == ["one"]
                                break
                            assert proc.poll() is None and time.monotonic() < until, "first delta did not commit"
                            time.sleep(.01)
                    (root / "append").touch()
                    journal = root / "state-test/crash.outbox"
                    until = time.monotonic() + 6
                    while b'"op":"completion"' not in journal.read_bytes():
                        assert time.monotonic() < until, "attempt failed to seal"
                        time.sleep(.01)
                crash(proc, binary)
                hub.release[path].set()
            finally:
                if path in hub.release:
                    hub.release[path].set()
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
                proc.stderr.close()
    finally:
        for gate in hub.release.values():
            gate.set()
        hub.shutdown()
    events = hub.requests["events"]
    completions = hub.requests["complete"]
    assert events[0][0] and events[0] == events[1], "event key or bytes changed across restart"
    assert len(events) >= 3, "late rows were not tested"
    assert len(completions) == 2 and completions[0] == completions[1]
    assert completions[0][0] == "complete:crash"
    complete = json.loads(completions[0][1])
    rows = [r for key, raw in events[1:] for r in json.loads(raw)["events"]]
    assert [r["seq"] for r in rows] == list(range(1, complete["last_seq"] + 1))
    assert [r["payload"]["text"] for r in rows if r["kind"] == "delta"] == ["one", "two"]
    assert complete["text"] == "onetwo" and complete["outcome"] == "completed"
    assert hub.starts == 1 and (root / "starts").read_text().count("started") == 1
    print("Two SIGKILL recoveries preserved event and completion keys, bytes, order and single launch")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            exercise(Path(tmp), server, Path(sys.argv[1]).resolve())
