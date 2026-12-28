"""Stall real Git checkout after it registers a generated session. Linux only."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from checkout_wait import PI, reaches
from lanes import git
from restart import Endpoint


def wrapped():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import supervisor
    popen = subprocess.Popen
    capture = supervisor.git_capture

    def launch(argv, *args, **kwargs):
        if argv[:3] == ["/usr/bin/git", "worktree", "add"]:
            root = Path(kwargs["cwd"]).parents[1]
            if not (root / "inside").exists():
                # No hooks or filter commands are installed in the repository.
                # Only the first checkout inherits this disposable test filter.
                kwargs["env"] = dict(kwargs["env"], GIT_CONFIG_COUNT="1",
                                     GIT_CONFIG_KEY_0="filter.probe.smudge",
                                     GIT_CONFIG_VALUE_0="/usr/bin/python3 " + str(root / "fake/stall.py"))
                proc = popen(argv, *args, **kwargs)
                proc.stall = True
                return proc
        return popen(argv, *args, **kwargs)

    def observe(proc, cancelled, **kwargs):
        if getattr(proc, "stall", False):
            kwargs["timeout"] = 2
        return capture(proc, cancelled, **kwargs)

    supervisor.subprocess.Popen = launch
    supervisor.git_capture = observe
    return supervisor.main()


STALL = r'''
from pathlib import Path
import signal
root = Path(__file__).parents[1]
checkout = root / "projects/sessions/bot-ops/task"
pointer = (checkout / ".git").read_text().strip()
assert pointer.startswith("gitdir: ")
admin = Path(pointer[8:])
assert admin.parent == root / "projects/bot-ops/.git/worktrees"
assert (admin / "locked").exists()
assert (admin / "gitdir").read_text().strip() == str(checkout / ".git")
assert (admin / "HEAD").read_text().strip() == "ref: refs/heads/rattle-session/ops/task"
(root / "inside").touch()
signal.pause()
'''


class Hub(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        h = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if h.offer is None:
                return self.answer({})
            aid, h.offer = h.offer, None
            return self.answer(dict(attempt=dict(id=aid, task=dict(id="task"), bot="ops",
                lane="task:task", config=dict(runtime="pi"), prompt="fixture", lease_seconds=120)))
        aid = self.path.split("/")[-2]
        if self.path.endswith("/started"):
            h.started.append(aid)
        if self.path.endswith("/events"):
            h.rows.setdefault(aid, []).extend(body["events"])
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            h.completed.append((aid, body["outcome"]))
            h.ready.set()
        return self.answer({})


def exercise(binary, case):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub):
        root = Path(tmp)
        base = root / "projects/bot-ops"
        base.mkdir(parents=True)
        checkout = root / "projects/sessions/bot-ops/task"
        branch = "rattle-session/ops/task"
        def local(*args):
            return git(root, "bot-ops", *args).strip()
        local("init", "-q", "-b", "main")
        (base / ".gitattributes").write_text("*.bin filter=probe\n")
        (base / "sample.bin").write_text("fixture payload\n")
        local("add", ".")
        local("commit", "-qm", "base")
        original = local("rev-parse", "HEAD")
        local("switch", "-qc", "unrelated")
        (base / "local").write_text("unpublished\n")
        local("add", "local")
        local("commit", "-qm", "private fixture change")
        tip = local("rev-parse", "HEAD")
        local("switch", "-q", "main")
        if case == "existing":
            local("branch", branch, tip)
        outside = root / "projects/independent"
        local("worktree", "add", "-q", "--detach", str(outside), "HEAD")
        (outside / "keep").write_text("unrelated edit")
        local("worktree", "lock", "--reason", "retained", str(outside))
        before = local("worktree", "list", "--porcelain")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        (root / "fake/stall.py").write_text(STALL)
        cfg = dict(runner_id="add", projects_dir="projects", repos={"ops": "projects/bot-ops"},
                   url=f"http://127.0.0.1:{hub.server_port}", token="synthetic",
                   synthetic_session_checkouts=True, synthetic_session_waits=True)
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.offer, hub.started, hub.completed, hub.rows = "first", [], [], {}
        hub.ready = threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        worker = subprocess.Popen([sys.executable, __file__, "--root", root,
                                   "--binary", binary, "run"], stdout=subprocess.DEVNULL)
        try:
            assert reaches(root / "inside"), (case, worker.poll(), hub.completed, hub.rows)
            assert "locked" in local("worktree", "list", "--porcelain")
            if case == "moved":
                local("update-ref", "refs/heads/" + branch, tip, original)
            assert hub.ready.wait(15), (case, worker.poll(), hub.completed)
            assert not hub.started and hub.completed == [("first", "interrupted")], (hub.started, hub.completed)
            assert "CheckoutTimeout" in json.dumps(hub.rows["first"]), hub.rows
            assert not checkout.exists() and not checkout.is_symlink(), case
            assert local("worktree", "list", "--porcelain") == before, case
            assert [p.name for p in (base / ".git/worktrees").iterdir()] == ["independent"]
            assert local("rev-parse", "HEAD") == original
            assert local("rev-parse", "unrelated") == tip
            assert (outside / "keep").read_text() == "unrelated edit"
            if case == "new":
                assert not local("branch", "--list", branch), "unclaimed new branch survived"
            else:
                assert local("rev-parse", branch) == tip, case
            if case != "moved":
                hub.ready.clear()
                hub.offer = "retry"
                assert hub.ready.wait(15), (case, worker.poll(), hub.completed)
                assert hub.started == ["retry"] and hub.completed[-1] == ("retry", "completed"), (
                    hub.started, hub.completed, hub.rows)
                assert (checkout / "sample.bin").read_text() == "fixture payload\n"
                assert (checkout / "local").exists() == (case == "existing")
                assert local("rev-parse", branch) == (tip if case == "existing" else original)
                assert (root / "opened").read_text().splitlines() == ["task"]
            print("PASS interrupted worktree add", case, hub.completed, flush=True)
        finally:
            if worker.poll() is None:
                worker.terminate()
            assert worker.wait(timeout=12) == 0
            hub.shutdown()


if __name__ == "__main__":
    if sys.argv[1] == "--root":
        sys.exit(wrapped())
    for mode in ("new", "existing", "moved"):
        exercise(str(Path(sys.argv[1]).resolve()), mode)
