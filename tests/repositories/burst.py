"""A generated checkout and bare local publication copy. No network Git operations."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

from restart import Endpoint, PI

NAME = "example/demo"


class Burst(Endpoint):
    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            return self.answer([dict(bot="demo", repository=self.server.repository, state="active",
                                     config=dict(runtime="pi"), burst_preparation="prepared")])
        self.answer([])

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            hub.reports.append(data["readiness"]["bots"].get("demo", {}))
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim") and not hub.claimed:
            hub.claimed = True
            return self.answer(dict(attempt=dict(id=hub.aid, bot="demo", burst_repository=hub.repository,
                                                prompt="synthetic", config=dict(runtime="pi"), lease_seconds=90)))
        if self.path.endswith("/started"):
            hub.launches.append(hub.aid)
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.result = data
            self.answer({})
            hub.done.set()
            return
        self.answer({})


def exercise(root, work, binary, git):
    seed = work / "initial"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    (seed / "AGENTS.md").write_text("original")
    git(seed, "add", "AGENTS.md")
    git(seed, "commit", "-qm", "fixture")
    source = work / "sources/demo"
    mirror = work / "mirrors/demo"
    source.parent.mkdir()
    mirror.parent.mkdir()
    git(work, "clone", "-q", "--no-local", "--bare", "--", str(seed), str(mirror))
    git(work, "clone", "-q", "--no-local", "--", str(mirror), str(source))
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    directory = root / "state-test"
    database = directory / "runner.sqlite"
    launch = [sys.executable, Path(__file__).resolve().parents[2] / "supervisor.py",
              "--root", root, "--binary", binary, "run"]
    with ThreadingHTTPServer(("127.0.0.1", 0), Burst) as hub:
        settings = dict(runner_id="test", token="synthetic", projects_dir="projects",
                        url=f"http://127.0.0.1:{hub.server_port}",
                        repos={"demo": "repository-fixture/sources/demo"},
                        synthetic_burst_checkouts={"demo": dict(source="demo", repository=NAME, publish=True)})
        (root / "runner.json").write_text(json.dumps(settings))
        threading.Thread(target=hub.serve_forever, daemon=True).start()

        def check(aid, expected, *, repository=NAME, recovered=None, edit=None):
            hub.aid, hub.repository = aid, repository
            hub.done, hub.result = threading.Event(), {}
            hub.reports, hub.launches, hub.claimed = [], [], recovered is not None
            if recovered:
                receipt = json.dumps(dict(id=aid, bot="demo", burst_repository=repository))
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("INSERT INTO attempts(id,payload,phase) VALUES(?,?,?)", (aid, receipt, recovered))
            (root / "append").unlink(missing_ok=True)
            (root / "starts").unlink(missing_ok=True)
            proc = subprocess.Popen(launch, stdout=subprocess.DEVNULL)
            try:
                if edit:
                    until = time.monotonic() + 10
                    while not (root / "starts").exists():
                        assert time.monotonic() < until and not hub.done.is_set() and proc.poll() is None, aid
                        time.sleep(.015)
                    (source / "AGENTS.md").write_text(edit)
                    if edit == "published":
                        git(source, "commit", "-qam", "completed turn")
                    (root / "append").touch()
                assert hub.done.wait(12), (aid, proc.poll())
                assert hub.result.get("burst_checkout") == expected, (aid, hub.result.get("burst_checkout"))
                assert hub.result["outcome"] == ("interrupted" if recovered or expected else "completed")
                assert hub.launches == ([aid] if edit else [])
                if not recovered:
                    assert hub.reports
                    assert hub.reports[0].get("burst_preparation") == ("prepared" if edit else None)
            finally:
                proc.terminate()
                assert proc.wait(timeout=10) == 0

        try:
            check("wrong", "mismatch", repository="example/other")
            check("release", None, edit="published")
            assert git(mirror, "show", "main:AGENTS.md") == "published"
            check("already", None, recovered="running")
            check("dirty", "unpublished", edit="unfinished")
            check("held", "mismatch")
            git(source, "commit", "-qam", "unscanned")
            check("ahead", "mismatch")
            check("interrupted", "unpublished", recovered="running")
            assert git(mirror, "show", "main:AGENTS.md") == "published"
            mirror.rename(work / "unavailable")
            check("pending", None, recovered="claimed")
            check("offline", "unpublished", recovered="running")
        finally:
            hub.shutdown()
