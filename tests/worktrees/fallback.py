"""Local approval and upstream evidence govern main checkout fallback."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint


PI = """
import json, os, pathlib, signal, sys
home = pathlib.Path(os.environ["HOME"])
lease = os.environ.get("TICO_LEASE_FILE")
if lease:
    label = pathlib.Path(lease)
    assert label.read_text() == "fixture-separate"
    def stopping(*_):
        if label.read_text() == "":
            (home / "pi-revoked").touch()
        os._exit(0)
    signal.signal(signal.SIGTERM, stopping)
for line in sys.stdin:
    row = json.loads(line)
    if row.get("type") != "prompt":
        continue
    with (home / "placements").open("a") as f:
        f.write(str(pathlib.Path.cwd().relative_to(home)) + "\\n")
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
    if lease:
        while True:
            signal.pause()
"""

UNSUPPORTED = {
    "dotted": '[branch.main]\n remote = .\n merge = refs/heads/fixture-upstream\n',
    "tabbed": '[branch\t"main"]\n remote = .\n merge = refs/heads/fixture-upstream\n',
    "remote": '[remote\t"origin"]\n url = ../other\n',
    "include": '[include]\n path = ignored-config\n',
    "partial": '[branch "main"]\n remote = .\n',
    "unknown": '[other]\n option = 1\n',
    "duplicate": '[core]\n bare = false\n',
}
JOBS = [("memory", "plain", True), ("ordinary", "plain", False), ("unmarked", "other", False),
        ("local", "local", False), ("local-memory", "local", True), ("broken", "broken", False),
        ("reserved", "occupied", False), ("separate", "session", True),
        ("unresolved", "unresolved", False), ("upstream", "tracked", False)]
JOBS.extend((bot, bot, False) for bot in UNSUPPORTED)


class Tasks(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.index >= len(JOBS) or hub.index != len(hub.done):
                return self.answer({})
            aid, bot, memory = JOBS[hub.index]
            hub.index += 1
            return self.answer(dict(attempt=dict(id=aid, bot=bot, task=dict(id="job"), lane="task:job",
                synthetic_lease=aid == "separate",
                config=dict(runtime="pi", memory_pass=memory), prompt="fixture", lease_seconds=90)))
        aid = self.path.split("/")[-2]
        if self.path.endswith("/started"):
            hub.started.append(aid)
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[aid] = body["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp,
            ThreadingHTTPServer(("127.0.0.1", 0), Tasks) as hub):
        root = Path(temp)
        repos = {bot: f"projects/bot-{bot}" for _, bot, _ in JOBS}
        for bot, path in repos.items():
            folder = root / path
            folder.mkdir(parents=True)
            if bot == "plain":
                (folder / ".rattle-unversioned").write_text("plain")
            elif bot == "other":
                os.mkfifo(folder / ".rattle-unversioned")
            else:
                git(root, folder.name, "init", "-q", "-b", "main")
                git(root, folder.name, "commit", "--allow-empty", "-qm", "seed")
        git(root, "bot-broken", "config", "branch.main.remote", "missing")
        git(root, "bot-broken", "config", "branch.main.merge", "refs/heads/main")
        git(root, "bot-tracked", "branch", "fixture-upstream")
        for bot in ("unresolved", "tracked"):
            git(root, f"bot-{bot}", "config", "branch.main.remote", ".")
            git(root, f"bot-{bot}", "config", "branch.main.merge", "refs/heads/fixture-upstream")
        for bot, fragment in UNSUPPORTED.items():
            with (root / repos[bot] / ".git/config").open("a") as stream:
                stream.write(fragment)
        reserved = root / "projects/sessions/bot-occupied/job"
        reserved.mkdir(parents=True)
        (reserved / "other").write_text("preserve")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        approved = {bot: path for bot, path in repos.items() if bot != "session"}
        cfg = dict(projects_dir="projects", runner_id="bases", token="synthetic",
                   repos=repos, url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_session_checkouts=True, synthetic_task_fallbacks=approved)
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.started, hub.done, hub.index, hub.finished = [], {}, 0, threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(35), (runner.poll(), hub.index, hub.started, hub.done)
            assert hub.started == ["ordinary", "local", "separate", "upstream"], hub.started
            assert all((outcome == "completed") == (aid in hub.started) for aid, outcome in hub.done.items())
            assert (root / "placements").read_text().splitlines() == [
                "projects/bot-plain", "projects/bot-local", ".rattle-personal/bases/session/memory-separate",
                "projects/sessions/bot-tracked/job"]
            assert (root / "projects/sessions/bot-session/job/.git").is_file()
            assert not (root / ".rattle-personal/bases/session/memory-separate").exists()
            assert (root / "pi-revoked").is_file(), "Pi must lose the fixture label before TERM"
            for bot in ("plain", "other", "local", "broken", "unresolved", *UNSUPPORTED):
                assert not (root / f"projects/sessions/bot-{bot}/job").exists()
            for bot, fragment in UNSUPPORTED.items():
                assert (root / repos[bot] / ".git/config").read_text().endswith(fragment)
            assert (root / "projects/bot-other/.rattle-unversioned").is_fifo()
            assert (reserved / "other").read_text() == "preserve"
            assert not git(root, "bot-broken", "remote")
            assert git(root, "bot-broken", "config", "branch.main.remote").strip() == "missing"
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("approved plain directory, memory isolation and unreadable upstream refusal passed")
