"""Exercise the lease worker while synchronous checkout preparation is blocked."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import Endpoint


JOBS = ("fresh", "stop", "collision", "retry", "drain")
SLOW = ("fresh", "stop", "retry", "drain")
PI = r'''
import json, os, pathlib, sys
here = pathlib.Path.cwd()
home = pathlib.Path(os.environ["HOME"])
assert here.parent.parent == home / "projects/sessions"
with (home / "opened").open("a") as f:
    f.write(here.name + "\n")
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
        print(json.dumps(dict(type="agent_settled")), flush=True)
'''


def reaches(path, seconds=7):
    until = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > until:
            return False
        time.sleep(.01)
    return True


def wrapped():
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    original = supervisor.Processes.action

    def action(self, request):
        root = self.root
        if request["op"] == "git" and request.get("cwd") in ("projects/bot-ops", "projects/bot-cold"):
            args = request["args"]
            for key in SLOW:
                bot = "cold" if key == "retry" else "ops"
                if args[:4] != ["worktree", "add", "-b", f"rattle-session/{bot}/{key}"]:
                    continue
                if key == "retry" and not (root / "retry-ready").exists():
                    break
                (root / f"inside-{key}").touch()
                if not reaches(root / f"allowed-{key}"):
                    return {"error": "test checkout wait expired"}
                reply = original(self, request)
                (root / f"returned-{key}").touch()
                return reply
        if request["op"] == "poll" and (root / "returned-drain").exists():
            (root / "scheduler-resumed").touch()
            if self.stopping:
                (root / "shutdown-observed").touch()
        return original(self, request)

    supervisor.Processes.action = action
    return supervisor.main()


class Waiting(Endpoint):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        root = hub.root
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, start_places=True))
        if self.path.endswith("/jobs/claim"):
            if hub.index == len(JOBS) or hub.index != len(hub.done):
                return self.answer({})
            key = JOBS[hub.index]
            hub.index += 1
            bot = "cold" if key in ("collision", "retry") else "ops"
            task = "retry" if bot == "cold" else key
            hub.when[key] = time.monotonic()
            return self.answer(dict(attempt=dict(id=key, bot=bot, task=dict(id=task), lane=f"task:{task}",
                config=dict(runtime="pi"), prompt="wait", lease_seconds=120,
                start_reserved=True, start_reservation_seconds=180)))
        key = self.path.split("/")[-2]
        trace = hub.trace.get(key, [])
        if self.path.endswith("/start-place"):
            if data.get("waiting"):
                hub.grace[key] = time.monotonic() - hub.when[key]
                if data["waiting"] != "pre-start requirements" or not (root / f"inside-{key}").exists():
                    trace.append("wrong-wait")
                trace.append("released")
                # The synthetic hub advances beyond the original reservation.
                # Only a renewal after release may unblock the Git request.
                hub.clock[key] = 181
                if key == "drain" and not reaches(root / "shutdown-observed"):
                    trace.append("missing-shutdown")
                return self.answer(dict(reserved=False, stop=key == "stop"))
            trace.append("grant" if (root / f"returned-{key}").exists() else "early-grant")
            return self.answer(dict(reserved=True))
        if self.path.endswith("/renew"):
            if hub.clock.get(key) == 181 and "renewed" not in trace:
                trace.append("renewed")
                (root / f"allowed-{key}").touch()
            return self.answer(dict(lease_seconds=120))
        if self.path.endswith("/started"):
            trace.append("start")
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            trace.append("complete")
            if key == "collision" and key not in hub.done:
                marker = root / "projects/.rattle-worktrees/5-retry-4-cold.json"
                hub.collision = json.loads(marker.read_text())["checkout_state"]
                git(root, "bot-cold", "branch", "-m", "rattle-session/cold", "previous-fixture")
                (root / "retry-ready").touch()
            hub.done[key] = data["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def exercise(binary):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Waiting) as hub):
        root = hub.root = Path(tmp)
        repos = {bot: f"projects/bot-{bot}" for bot in ("ops", "cold")}
        for bot, folder in repos.items():
            (root / folder).mkdir(parents=True)
            git(root, f"bot-{bot}", "init", "-q", "-b", "main")
            git(root, f"bot-{bot}", "commit", "--allow-empty", "-qm", "seed")
        git(root, "bot-cold", "branch", "rattle-session/cold")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        cfg = dict(projects_dir="projects", runner_id="blocking", token="synthetic",
                   repos=repos, url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_session_checkouts=True, synthetic_renew_ms=170)
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.done, hub.index, hub.finished = {}, 0, threading.Event()
        hub.trace = {key: [] for key in JOBS}
        hub.when, hub.grace, hub.clock = {}, {}, {}
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, __file__, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert reaches(root / "scheduler-resumed", 30), (runner.poll(), hub.trace, hub.done)
            # The checkout has finished, so cancellation cannot invalidate the
            # Git operation. The release acknowledgement is still outstanding.
            runner.terminate()
            assert hub.finished.wait(10), (runner.poll(), hub.trace, hub.done)
            assert runner.wait(timeout=10) == 0
            assert hub.collision == "initializing"
            assert hub.done == dict(fresh="completed", stop="interrupted", collision="failed",
                                    retry="completed", drain="interrupted"), hub.done
            assert (root / "opened").read_text().splitlines() == ["fresh", "retry"]
            for key in SLOW:
                trace = hub.trace[key]
                assert hub.grace[key] >= 1.4 and trace[:2] == ["released", "renewed"], (key, trace)
                if key in ("fresh", "retry"):
                    assert trace[-2:] == ["start", "complete"], (key, trace)
                    assert trace[2:-2] and set(trace[2:-2]) == {"grant"}, (key, trace)
                else:
                    assert trace[2:] == ["complete"], (key, trace)
        finally:
            if runner.poll() is None:
                runner.terminate()
                runner.wait(timeout=12)
            hub.shutdown()
    print("start place released across synchronous Git, renewed, reacquired, stopped and drained passed")


if __name__ == "__main__":
    sys.exit(wrapped())
