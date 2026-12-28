"""Synthetic completed turns, durable artifact records and loopback uploads."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
payload = b"synthetic\x00\xff\x80"
report = "reports/a + #1.png"
refused = "reports/refused.md"
held = "reports/held.txt"
changed = "reports/changed.txt"


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        incoming = self.rfile.read(int(self.headers["Content-Length"]))
        address = urlsplit(self.path)
        key = self.headers.get("Idempotency-Key")
        hub = self.server
        if address.path.endswith("/files/uploads"):
            query = {name: values[0] for name, values in parse_qs(address.query).items()}
            path = query["path"]
            assert self.headers["Content-Type"] == "application/octet-stream"
            assert query["bot"] == "test" and query["name"] == Path(path).name
            if path == report:
                assert query["modified"] == "1757000000.000"
            hub.uploads.append((path, key, incoming, query.get("sync")))
            if path == refused and "sync" not in query:
                self.reply({}, 400)
            elif path == report and not hub.retried:
                hub.retried = True
                self.reply({}, 503)
            else:
                self.reply({})
            return
        body = json.loads(incoming)
        if address.path.endswith("/files/dates"):
            assert key.startswith("file-dates:test:")
            assert all(set(row) == {"path", "modified", "digest"} for row in body["files"])
            hub.dates.append({row["path"]: row["digest"] for row in body["files"]})
            hub.modified.update({row["path"]: row["modified"] for row in body["files"]})
            if len(hub.dates) == 1:
                (hub.repo / changed).write_text("new edition")
            self.reply({"known": [held]})
        elif address.path.endswith("/jobs/claim") and not hub.claimed:
            hub.claimed = True
            self.reply(dict(attempt=dict(id=hub.aid, bot="test", config=dict(runtime="pi"),
                                         lease_seconds=60, prompt="report")))
        elif address.path.endswith("/events"):
            self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        elif address.path.endswith("/complete"):
            hub.finished = body.get("outcome") == "completed"
            self.reply({})
        else:
            self.reply({})


def run(root, hub, aid, expected):
    hub.aid = aid
    hub.claimed = False
    hub.finished = False
    ledger = root / "state-sim" / "artifacts.json"
    command = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    worker = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 30
        while time.monotonic() < end and worker.poll() is None:
            if hub.finished and ledger.exists():
                rows = json.loads(ledger.read_text())
                if {r["path"]: r["phase"] for r in rows} == expected:
                    assert ledger.stat().st_mode & 0o777 == 0o600
                    return
            time.sleep(0.05)
        raise AssertionError("artifact outbox did not settle")
    finally:
        if worker.poll() is None:
            worker.terminate()
        worker.wait(timeout=10)
        assert worker.returncode == 0


def exercise(root, hub):
    repo = root / "bots" / "bot-test"
    (repo / "reports").mkdir(parents=True)
    (repo / report).write_bytes(payload)
    (repo / held).write_text("already present")
    (repo / refused).write_text("reject")
    (repo / changed).write_text("first edition")
    git_env = dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_DATE="1757000000 +0000", GIT_COMMITTER_DATE="1757000000 +0000")
    for args in [["init", "-q"], ["add", "--", report, changed],
                 ["-c", "user.name=Fixture", "-c", "user.email=test@example.test",
                  "commit", "-q", "-m", "tracked files"]]:
        subprocess.run(["git", *args], cwd=repo, env=git_env, check=True)
    os.utime(repo / report, (1760000000, 1760000000))
    for name in ["secret.txt", "bad.exe", "empty.txt", "program.txt"]:
        data = b"" if name == "empty.txt" else b"\x7fELFstuff" if name == "program.txt" else b"skip"
        (repo / "reports" / name).write_bytes(data)
    (repo / "outside.md").write_text("outside")
    (repo / "reports/link.md").symlink_to(repo / "outside.md")
    os.link(repo / "outside.md", repo / "reports/hard.md")
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text("""
import json,sys
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        print(json.dumps(dict(type="message_end",message=dict(role="assistant",content="written"))),flush=True)
        print(json.dumps(dict(type="agent_settled")),flush=True)
""")
    settings = dict(runner_id="sim", projects_dir="bots", synthetic_files=True,
                    url=f"http://127.0.0.1:{hub.server_port}")
    (root / "runner.json").write_text(json.dumps(settings))
    hub.repo = repo
    hub.retried = False
    hub.dates = []
    hub.modified = {}
    hub.uploads = []
    expected = {held: "done", report: "done", refused: "failed", changed: "stale"}
    run(root, hub, "first", expected)
    assert list(hub.dates[0].keys()) and set(hub.dates[0]) == set(expected)
    assert hub.modified[report] == hub.modified[changed] == 1757000000
    key = f"file:test:{digest(report.encode())[:16]}:{digest(payload)[:32]}:t"
    assert [r for r in hub.uploads if r[0] == report] == [(report, key, payload, None)] * 2
    declines = [r for r in hub.uploads if r[0] == refused]
    assert len(declines) == 2 and declines[1] == (refused, declines[0][1] + ":not-synced", b"", "failed")
    assert len(hub.uploads) == 4
    marker = repo / ".tico-make-page-attempt"
    marker.write_text("fixture")
    run(root, hub, "page", expected)
    assert len(hub.dates) == 1 and len(hub.uploads) == 4
    marker.unlink()
    expected[changed] = "done"
    run(root, hub, "second", expected)
    assert hub.dates[1:] == [{changed: digest(b"new edition")}]
    assert hub.modified[changed] == int((repo / changed).stat().st_mtime)
    assert len(hub.uploads) == 5 and hub.uploads[-1][2] == b"new edition"
    # Two metadata batches share one turn's allowance. Newer files go first.
    for i in range(501):
        name = f"reports/batch-{i}.txt"
        (repo / name).write_text(f"test {i}")
        os.utime(repo / name, (1700000000 + i, 1700000000 + i))
        expected[name] = "done" if i >= 461 else "stale"
    run(root, hub, "third", expected)
    assert [len(batch) for batch in hub.dates[2:]] == [500, 1]
    assert [r[0] for r in hub.uploads[5:]] == [f"reports/batch-{i}.txt" for i in range(500, 460, -1)]


with tempfile.TemporaryDirectory(prefix="runner-rattle-publication-", dir="/tmp") as scratch:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(scratch), hub)
        finally:
            hub.shutdown()
            thread.join(timeout=5)
print("Synthetic file dates, batching, stale bytes, binary retry and refusal reporting passed")
