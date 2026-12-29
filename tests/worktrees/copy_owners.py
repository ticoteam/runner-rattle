"""Swap generated room paths during copy, before grant and before startup."""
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

BASE = ".rattle-personal/guard/assistant"
JOBS = ("source-link", "after-clone", "folder", "admin", "marker", "control")
PI = r'''
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
with (root / "launched").open("a") as f:
    f.write(pathlib.Path.cwd().name + "\n")
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
        print(json.dumps(dict(type="agent_settled")), flush=True)
'''


def marker(root, key):
    return root / f"projects/.rattle-worktrees/5-guard-9-assistant-{key}.copy"


def replace(folder):
    folder.rename(folder.with_name(folder.name + "-held"))
    folder.mkdir()
    (folder / "other").write_text("new occupant")


def wrapped():
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    original = supervisor.Processes.action

    def action(self, req):
        if req["op"] == "git" and req.get("cwd") == "projects/bot-assistant" and req["args"] == [
                "clone", "-q", "--no-local", "--", ".", f"../../{BASE}/source-link"]:
            empty = self.root / BASE / "source-link"
            empty.rmdir()
            empty.symlink_to(self.root / "target", target_is_directory=True)
        result = original(self, req)
        if req["op"] == "git" and req.get("cwd") == f"{BASE}/after-clone" and req["args"] == ["remote"]:
            replace(self.root / BASE / "after-clone")
        return result

    supervisor.Processes.action = action
    return supervisor.main()


class Owners(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, start_places=True))
        if self.path.endswith("/jobs/claim"):
            if hub.index >= len(JOBS) or hub.index != len(hub.done):
                return self.answer({})
            key = JOBS[hub.index]
            hub.index += 1
            return self.answer(dict(attempt=dict(id=key, bot="assistant", personal=True, lease_seconds=90,
                start_reserved=False, start_reservation_seconds=180, conversation=dict(id=key, scope="personal"),
                config=dict(runtime="pi"), prompt="room")))
        key = self.path.split("/")[-2]
        if self.path.endswith("/start-place"):
            if body.get("waiting"):
                return self.answer(dict(reserved=False))
            if key not in hub.granted:
                here = hub.root / BASE / key
                if key == "folder":
                    replace(here)
                if key == "admin":
                    replace(here / ".git")
                if key == "marker":
                    record = marker(hub.root, key)
                    owner = json.loads(record.read_text())
                    owner["attempt"] = "disputed"
                    record.write_text(json.dumps(owner))
                hub.granted.append(key)
            return self.answer(dict(reserved=True))
        if self.path.endswith("/started"):
            hub.started.append(key)
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[key] = body["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Owners) as hub):
        root = hub.root = Path(tmp)
        base = root / BASE
        (root / "target").mkdir()
        (root / "target/keep").write_text("unchanged")
        repo = root / "projects/bot-assistant"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        git(root, repo.name, "commit", "--allow-empty", "-qm", "seed")
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        cfg = dict(projects_dir="projects", runner_id="guard", token="synthetic", bot="assistant",
                   repos=dict(assistant="projects/bot-assistant"), url=f"http://127.0.0.1:{hub.server_port}")
        (root / "runner.json").write_text(json.dumps(cfg))
        for room in ("stale", "alias", "occupied"):
            subprocess.run([sys.executable, supervisor, "--root", root, "--binary", binary,
                            "worktree", "personal", room, f"old-{room}"], stdout=subprocess.DEVNULL,
                           check=True, timeout=10)
        (base / "alias").rename(base / "alias-held")
        (base / "alias").symlink_to(root / "target", target_is_directory=True)
        replace(base / "occupied" / ".git")
        (base / "unregistered").mkdir()
        hub.done, hub.index, hub.finished = {}, 0, threading.Event()
        hub.started, hub.granted = [], []
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, __file__, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(32), (runner.poll(), hub.index, hub.granted, hub.started, hub.done)
            assert hub.granted == ["folder", "admin", "marker", "control"], hub.granted
            assert hub.started == ["control"] and (root / "launched").read_text() == "control\n"
            assert all(result == ("completed" if key == "control" else "failed")
                       for key, result in hub.done.items()), hub.done
            until = time.monotonic() + 4
            while marker(root, "control").exists():
                assert time.monotonic() < until
                time.sleep(.02)
            for key in ("control", "stale"):
                assert not (base / key).exists() and not marker(root, key).exists()
            for key in ("alias", "source-link"):
                assert (base / key).is_symlink() and marker(root, key).is_file()
            for key in ("occupied/.git", "admin/.git", "folder", "after-clone"):
                assert (base / key / "other").read_text() == "new occupant"
                assert (base / (key + "-held")).is_dir()
            assert (root / "target/keep").read_text() == "unchanged"
            assert (base / "unregistered").is_dir()
            assert json.loads(marker(root, "marker").read_text())["attempt"] == "disputed"
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("private ownership before grant, clone substitution and selective startup sweep passed")


if __name__ == "__main__":
    sys.exit(wrapped())
