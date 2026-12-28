"""Synthetic completed turns, durable artifact records and loopback uploads."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import sqlite3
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
                assert query["commit"] == hub.head
            elif path == "linked/published.md":
                assert query["modified"] == "1757000000.000" and query["commit"] == hub.linked_head
            else:
                assert "commit" not in query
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
            self.reply(dict(attempt=dict(id=hub.aid, bot="test", config=dict(runtime="pi"), synthetic_pushed=True,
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
    hub.claimed = aid is None
    hub.finished = aid is None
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
    for args in [["init", "-q", "-b", "main"], ["add", "--", report, changed],
                 ["-c", "user.name=Fixture", "-c", "user.email=test@example.test",
                  "commit", "-q", "-m", "tracked files"], ["branch", "mirror"],
                 ["branch", "--quiet", "--set-upstream-to=mirror", "main"]]:
        subprocess.run(["git", *args], cwd=repo, env=git_env, check=True)
    hub.head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, env=git_env, text=True).strip()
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
    journal = root / "state-sim" / "artifact-intake.json"
    assert journal.stat().st_mode & 0o777 == 0o600 and json.loads(journal.read_text()) == []
    database = root / "state-sim" / "runner.sqlite"
    with sqlite3.connect(database) as db:
        assert set(db.execute("SELECT rel,phase,tries FROM file_outbox")) == {
            (report, "done", 1), (refused, "failed", 1), (changed, "stale", 0)}
        assert set(db.execute("SELECT rel FROM file_published JOIN file_dated USING(bot,rel)")) == {
            (held,), (report,)}
        assert dict(db.execute("SELECT rel,reason FROM file_refused")) == {
            "reports/secret.txt": "credential-like name", "reports/bad.exe": "program or unsupported type",
            "reports/empty.txt": "empty file", "reports/program.txt": "executable signature",
            "reports/link.md": "symbolic link", "reports/hard.md": "multiple hard links"}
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
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT count(*) FROM file_refused").fetchone() == (6,)

    # A completed turn was journaled, then the worker stopped before the
    # scan began. No job will be offered during recovery.
    (repo / "release").mkdir()
    (repo / "release/restart.md").write_text("from journal")
    (repo / "release/omitted.md").write_text("excluded")
    journal.write_text(json.dumps([dict(
        root="bots/bot-test", bot="test", id="restart", skip_files=["release/omitted.md"],
        config=dict(files=dict(publish=["release"])),
    )]))
    expected["release/restart.md"] = "done"
    run(root, hub, None, expected)
    assert json.loads(journal.read_text()) == []
    assert hub.dates[4:] == [{"release/restart.md": digest(b"from journal")}]
    assert hub.uploads[-1][2] == b"from journal"
    # Script-like source documents and hidden files can be work products.
    # Never descend into a hidden directory, or read excluded file bytes.
    folder = repo / "formats"
    (folder / ".cache").mkdir(parents=True)
    (folder / ".cache/ignore.md").write_text("not a candidate")
    accepted = {".gitignore": b"*.log", "Makefile": b"all:\n",
                "fit.py": b"#!/usr/bin/env python3\n", "cities.csv": b"MZ,Maputo\n",
                "captions.srt": b"subtitles", "sample.bin": b"fixture\x00",
                "prod.env.md": b"fixture notes", "environment.csv": b"fixture,example"}
    for name, data in accepted.items():
        (folder / name).write_bytes(data)
        expected[f"formats/{name}"] = "done"
    excluded_names = ["env.json", "sample_ENV.csv", "stage-env.jsonl", ".env.md", "stage env.xml"]
    for name in excluded_names:
        (folder / name).write_text("synthetic marker")
    for name, data in [("tool.exe.", b"skip"), ("run", b"#!fixture"),
                       ("fat", b"\xca\xfe\xba\xbf"), ("api_keys.csv", b"skip")]:
        (folder / name).write_bytes(data)
    with (folder / "large.pdf").open("wb") as output:
        output.truncate(26 * 1024 * 1024)
    journal.write_text(json.dumps([dict(root="bots/bot-test", bot="test", id="formats",
                                        config=dict(files=dict(publish=["formats"])))]))
    run(root, hub, None, expected)
    assert hub.dates[5:] == [{f"formats/{name}": digest(data) for name, data in accepted.items()}]
    with sqlite3.connect(database) as db:
        assert dict(db.execute("SELECT rel,reason FROM file_refused WHERE rel NOT LIKE 'reports/%'")) == {
            "release/omitted.md": "excluded by turn", "formats/tool.exe.": "program or unsupported type",
            "formats/run": "script", "formats/fat": "executable signature",
            **{f"formats/{name}": "credential-like name" for name in excluded_names},
            "formats/api_keys.csv": "credential-like name", "formats/large.pdf": "larger than 25 MiB"}

    # The linked checkout's .git is a file. Only a valid two-way registration
    # in the generated fixture is eligible to supply commit metadata.
    (repo / "linked").mkdir()
    (repo / "renewed").mkdir()
    for name in ("linked/published.md", "linked/edited.md", "renewed/unregistered.md"):
        (repo / name).write_text("committed")
    for args in [["add", "--", "linked", "renewed"],
                 ["-c", "user.name=Fixture", "-c", "user.email=test@example.test",
                  "commit", "-q", "-m", "linked files"],
                 ["worktree", "add", "--quiet", "-b", "linked", "--", "../bot-linked", "HEAD"],
                 ["branch", "--quiet", "--set-upstream-to=main", "linked"]]:
        subprocess.run(["git", *args], cwd=repo, env=git_env, check=True)
    work = repo.parent / "bot-linked"
    hub.linked_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, env=git_env, text=True).strip()
    (work / "linked/edited.md").write_text("altered contents")
    for name in ("linked/published.md", "linked/edited.md", "renewed/unregistered.md"):
        os.utime(work / name, (1762000000, 1762000000))
    def publish(folder, names):
        journal.write_text(json.dumps([dict(root="bots/bot-linked", bot="test", id=folder, synthetic_pushed=True,
                                            config=dict(files=dict(publish=[folder])))]))
        expected.update({name: "done" for name in names})
        run(root, hub, None, expected)
        assert set(hub.dates[-1]) == set(names)
    publish("linked", ("linked/published.md", "linked/edited.md"))
    assert hub.modified["linked/published.md"] == 1757000000
    assert hub.modified["linked/edited.md"] == 1762000000
    backlink = repo / ".git/worktrees/bot-linked/gitdir"
    assert Path(backlink.read_text().strip()) == work / ".git"
    backlink.write_text(str(repo / ".git") + "\n")
    publish("renewed", ("renewed/unregistered.md",))
    assert hub.modified["renewed/unregistered.md"] == 1762000000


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
