"""An unstarted task can renew and drain while a checkout lock remains held."""
import fcntl
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from checkout_wait import PI
from lanes import git
from restart import Endpoint


def wrapped():
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    original = supervisor.Processes.action

    def action(self, request):
        if request["op"] == "git" and request.get("cwd") == "projects/bot-ops" and \
                request.get("args", [])[:4] == ["worktree", "add", "-b", "rattle-session/ops/timeout"]:
            (self.root / "timeout-called").touch()
            # Exercise normal supervisor error translation at the checkout
            # boundary without installing a Git filter or calling a shell.
            raise subprocess.TimeoutExpired("git", 1)
        return original(self, request)

    supervisor.Processes.action = action
    return supervisor.main()


class Hub(Endpoint):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, start_places=True))
        if self.path.endswith("/jobs/claim"):
            if hub.claimed:
                return self.answer({})
            hub.claimed = time.monotonic()
            return self.answer(dict(attempt=dict(id=hub.task, bot="ops", task=dict(id=hub.task),
                lane="task:" + hub.task, prompt="wait", lease_seconds=120,
                config=dict(runtime="pi", harness="pi", model="synthetic",
                            fallback=dict(harness="pi", model="synthetic-2")),
                start_reserved=True, start_reservation_seconds=180)))
        if self.path.endswith("/start-place"):
            if data.get("waiting"):
                hub.server_seconds = 181
                hub.waiting.append((data["waiting"], time.monotonic() - hub.claimed))
                return self.answer(dict(reserved=False))
            hub.trace.append("grant")
            return self.answer(dict(reserved=True))
        if self.path.endswith("/renew"):
            if hub.waiting:
                hub.renewed_at = hub.server_seconds
                hub.renewed.set()
            return self.answer(dict(lease_seconds=120))
        if self.path.endswith("/started"):
            hub.trace.append("started")
        if self.path.endswith("/events"):
            hub.events.extend(data["events"])
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.trace.append(data["outcome"])
            hub.done.set()
        self.answer({})


def exclusive(path):
    deadline = time.monotonic() + 1
    with path.open("ab") as file:
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(.005)


def case(binary, key):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub):
        root = Path(tmp)
        repo = root / "projects/bot-ops"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        git(root, repo.name, "commit", "--allow-empty", "-qm", "seed")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        cfg = dict(projects_dir="projects", runner_id="sessionwaits", token="synthetic",
                   repos=dict(ops="projects/bot-ops"), url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_session_checkouts=True, synthetic_session_waits=True, synthetic_renew_ms=160)
        if key == "publish":
            cfg["synthetic_initial_publication"] = True
            leaf = ".rattle-published/bot-ops"
            receiver = root / "projects" / leaf
            receiver.mkdir(parents=True)
            git(root, leaf, "init", "-q", "--bare", "-b", "main")
            admin, dest = (repo / ".git").stat(), receiver.stat()
            seal = json.dumps(dict(bot="ops", runner="sessionwaits",
                admin=f"{admin.st_dev}-{admin.st_ino}", destination=f"{dest.st_dev}-{dest.st_ino}"))
            for directory in (repo / ".git", receiver):
                (directory / "rattle-publish").write_text(seal)
        if key == "refresh":
            cfg["synthetic_standing"] = True
            admin = (repo / ".git").stat()
            (repo / ".git/rattle-standing").write_text(json.dumps(dict(bot="ops", runner="sessionwaits",
                admin=f"{admin.st_dev}-{admin.st_ino}")))
            (root / "fake/pi.py").write_text(PI.replace('assert here.parent.parent == home / "projects/sessions"',
                'assert here == home / "projects/sessions/bot-ops/refresh" and "How you work in Tico" in (here / "AGENTS.md").read_text()'))
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.task, hub.claimed, hub.events, hub.trace, hub.waiting = key, None, [], [], []
        hub.server_seconds, hub.renewed_at = 0, None
        hub.renewed, hub.done = threading.Event(), threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        copy = root / "projects/.rattle-copy-permit"
        gate = repo / ".git/tico-lock-recovery"
        lock, other = (copy, gate) if key == "timeout" else (gate, copy)
        if key == "publish":
            lock, other = root / "projects/.rattle-publish-permit", gate
        checkout = root / "projects/sessions/bot-ops" / key
        with lock.open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            runner = subprocess.Popen([sys.executable, __file__, "--root", root, "--binary", binary, "run"],
                                      stdout=subprocess.DEVNULL)
            try:
                assert hub.renewed.wait(8), (key, runner.poll(), hub.waiting, hub.trace)
                assert hub.renewed_at == 181
                assert not (repo / "AGENTS.md").exists()
                assert len(hub.waiting) == 1 and hub.waiting[0][0] == "pre-start requirements"
                assert hub.waiting[0][1] >= 1.4 and hub.trace == []
                assert not checkout.exists() and not (root / "timeout-called").exists()
                exclusive(other)
                if key == "publish":
                    exclusive(copy)
                    assert not git(root, leaf, "for-each-ref", "refs/heads")
                if key == "drain":
                    runner.terminate()
                else:
                    fcntl.flock(held, fcntl.LOCK_UN)
                assert hub.done.wait(10), (key, runner.poll(), hub.trace)
                if key != "drain":
                    runner.terminate()
                assert runner.wait(timeout=10) == 0
                if key == "refresh":
                    assert hub.trace[0] == "grant" and hub.trace[-2:] == ["started", "completed"], hub.trace
                    assert (root / "opened").read_text().splitlines() == ["refresh"]
                    assert git(root, repo.name, "show", "HEAD:AGENTS.md") == (repo / "AGENTS.md").read_text()
                elif key in ("released", "publish"):
                    assert hub.trace[0] == "grant" and hub.trace[-2:] == ["started", "completed"], hub.trace
                    assert (root / "opened").read_text().splitlines() == [key]
                    assert (checkout / ".git").is_file()
                    if key == "publish":
                        assert git(root, leaf, "rev-parse", "refs/heads/main") == git(root, repo.name, "rev-parse", "HEAD")
                        assert not git(root, leaf, "remote")
                else:
                    assert hub.trace == ["interrupted"], hub.trace
                    assert not checkout.exists() and not (root / "opened").exists()
                    assert not git(root, repo.name, "branch", "--list", "rattle-session/ops/" + key)
                details = [e["payload"] for e in hub.events if e["payload"].get("error_type") == "CheckoutTimeout"]
                if key == "timeout":
                    assert (root / "timeout-called").is_file()
                    records = (root / "state-sessionwaits/flight.ndjson").read_text().splitlines()
                    failures = [r for r in map(json.loads, records)
                                if r["kind"] == "runner.git" and r.get("verb") == "worktree"
                                and r.get("fault") == "io"]
                    assert failures and all(set(r) == {"v", "ts", "kind", "ms", "verb", "fault"}
                                            for r in failures)
                    assert len(details) == 1 and details[0]["runner_error"].startswith(
                        "the task's checkout did not finish in time"), details
                else:
                    assert not details
                fcntl.flock(held, fcntl.LOCK_UN)
                exclusive(gate)
                exclusive(copy)
            finally:
                if runner.poll() is None:
                    runner.terminate()
                    runner.wait(timeout=12)
                hub.shutdown()


def exercise(binary):
    for case_name in ("timeout", "drain", "released", "refresh", "publish"):
        case(binary, case_name)
    print("cold copy and Git waits renewed, unstarted checkout timeout, drain and resumed placement passed")


if __name__ == "__main__":
    sys.exit(wrapped())
