"""Loopback managed placement with a held sync gate and an invalid later listing."""
import fcntl
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading

from restart import Endpoint, PI

JOBS = [("blocked", "held"), ("private", "absent"), ("ready", "pi"), ("lost-rules", "pi"),
        ("branch", "pi"), ("origin", "pi"), ("replaced", "pi"), ("stale", "pi")]


def before_claim(hub, aid):
    base, work, git = hub.base, hub.work, hub.git
    if aid == "lost-rules":
        (base / "AGENT.md").rename(work / "held-rules")
        (base / "AGENT.md").symlink_to(work / "held-rules")
    if aid == "branch":
        git(base, "checkout", "-qb", "different")
    if aid == "origin":
        git(base, "remote", "set-url", "origin", str(work / "mirrors/demo__other"))
    if aid == "replaced":
        moved = work / "original"
        base.rename(moved)
        git(work, "clone", "--no-local", "-q", "--", str(work / "mirrors/demo__available"), str(base))
        (base / ".git/tico-managed").write_bytes((moved / ".git/tico-managed").read_bytes())
        assert base.stat().st_ino != moved.stat().st_ino
        assert git(base, "rev-parse", "HEAD") == git(moved, "rev-parse", "HEAD")


def after_claim(hub, aid):
    base, work, git = hub.base, hub.work, hub.git
    if aid == "lost-rules":
        assert (base / "AGENT.md").is_symlink() and (work / "held-rules").read_text() == "registered"
        (base / "AGENT.md").unlink()
        (work / "held-rules").rename(base / "AGENT.md")
    if aid == "branch":
        assert git(base, "branch", "--show-current") == "different"
        git(base, "checkout", "-q", "main")
    if aid == "origin":
        assert git(base, "remote", "get-url", "origin") == str(work / "mirrors/demo__other")
        git(base, "remote", "set-url", "origin", str(work / "mirrors/demo__available"))
    if aid == "replaced":
        base.rename(work / "substitute")
        (work / "original").rename(base)


class Assignments(Endpoint):
    def do_GET(self):
        if not self.path.endswith("/runners/me/repositories"):
            return self.answer([])
        hub = self.server
        hub.lists += 1
        rows = [dict(full_name=f"demo/{key}") for key in ("held", "other", "available")]
        if len(hub.outcomes) >= len(JOBS) - 1:
            hub.invalid = True
            rows.append(dict(full_name="DEMO/available"))
        self.answer(dict(repositories=rows))

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            if "repositories" in data:
                hub.states = {r["full_name"]: r["state"] for r in data["repositories"]}
                if hub.states == {"demo/held": "cloning", "demo/other": "cloned", "demo/available": "cloned"}:
                    if not hub.first:
                        hub.first = hub.lists
            elif hub.invalid:
                hub.withdrawn = True
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if not hub.first or hub.claimed != len(hub.outcomes):
                return self.answer({})
            if hub.claimed >= len(JOBS) or (hub.claimed == len(JOBS)-1 and not hub.withdrawn):
                return self.answer({})
            aid, bot = JOBS[hub.claimed]
            hub.claimed += 1
            before_claim(hub, aid)
            return self.answer(dict(attempt=dict(id=aid, bot=bot, prompt="synthetic", personal=aid == "private",
                                                 config=dict(runtime="pi"), lease_seconds=90)))
        aid = self.path.split("/")[-2]
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/started"):
            hub.starts.append(aid)
        if self.path.endswith("/complete"):
            if aid not in hub.outcomes:
                after_claim(hub, aid)
            hub.outcomes[aid] = data["outcome"]
            if len(hub.outcomes) == len(JOBS):
                hub.done.set()
        self.answer({})


def exercise(root, work, create, git, binary):
    for key in ("held", "other", "available"):
        create(work / "sources" / key)
    source = work / "sources/available"
    (source / "AGENT.md").write_text("registered")
    git(source, "add", "--", "AGENT.md")
    git(source, "commit", "-qm", "add instructions")
    (root / "fake").mkdir()
    (root / "append").touch()
    observed = "(home/'observed').write_text(str(pathlib.Path.cwd().relative_to(home)))\n"
    (root / "fake/pi.py").write_text(PI.replace("with (home/'starts')", observed + "with (home/'starts')"))
    with (work / "demo__held.sync").open("x") as lock, ThreadingHTTPServer(("127.0.0.1", 0), Assignments) as hub:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        hub.claimed, hub.first, hub.lists = 0, 0, 0
        hub.base, hub.work, hub.git = work / "bases/demo__available", work, git
        hub.states, hub.outcomes, hub.starts = {}, {}, []
        hub.invalid, hub.withdrawn, hub.done = False, False, threading.Event()
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="managed", token="synthetic",
                   synthetic_repository_instructions={"demo/available": True},
                   projects_dir="projects", synthetic_repository_sources={
                       f"demo/{key}": key for key in ("held", "other", "available", "absent")},
                   synthetic_repository_bots=dict(pi="demo/available", held="demo/held", absent="demo/absent"))
        (root / "runner.json").write_text(json.dumps(cfg))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        host = Path(__file__).resolve().parents[2] / "supervisor.py"
        runner = subprocess.Popen([sys.executable, host, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(34), (runner.poll(), hub.lists, hub.states, hub.starts, hub.outcomes, hub.withdrawn)
            assert hub.first == 1 and hub.invalid and hub.withdrawn
            assert hub.starts == ["ready"], hub.starts
            assert all((outcome == "completed") == (aid == "ready") for aid, outcome in hub.outcomes.items())
            assert (root / "observed").read_text() == "repository-fixture/bases/demo__available"
            assert (work / "substitute/data.txt").read_text() == "first"
            assert not (work / "bases/demo__held").exists() and not (root / ".rattle-personal").exists()
            index = json.loads((work / "index.json").read_text())
            for name in ("other", "available"):
                assert (work / "bases" / f"demo__{name}" / "data.txt").read_text() == "first"
                assert "left_at" not in index[f"demo/{name}"]
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
