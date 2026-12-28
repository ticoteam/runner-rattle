"""Interrupt the owned synthetic runner on both sides of a conditional archive ref write."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import crash
from space import Low


CASES = ("before", "after", "edited", "occupied")
PREFIX = "refs/rattle/session-wip/interrupt/away/"


def wrapped():
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    original = supervisor.Processes.action

    def action(self, request):
        if request["op"] != "git":
            return original(self, request)
        args = request["args"]
        name = Path(request["cwd"]).name
        if name not in CASES or request["cwd"] != "projects/sessions/bot-away/" + name:
            return original(self, request)
        if args == ["stash", "create"]:
            with (self.root / "created").open("a") as f:
                f.write(name + "\n")
        if args[:2] != ["update-ref", PREFIX + name] or not (self.root / ("pause-" + name)).exists():
            return original(self, request)
        if name == "after":
            assert "error" not in original(self, request)
        (self.root / ("reached-" + name)).touch()
        deadline = time.monotonic() + 12
        while self.caller.poll() is None:
            assert time.monotonic() < deadline
            time.sleep(.01)
        return {"error": "test process ended"}

    supervisor.Processes.action = action
    return supervisor.main()


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          ThreadingHTTPServer(("127.0.0.1", 0), Low) as hub):
        root = Path(tmp)
        base = root / "projects/bot-away"
        base.mkdir(parents=True)
        git(root, base.name, "init", "-q", "-b", "main")
        (base / "draft").write_text("original")
        git(root, base.name, "add", "--", "draft")
        git(root, base.name, "commit", "-qm", "seed")
        seed = git(root, base.name, "rev-parse", "HEAD").strip()
        cfg = dict(runner_id="interrupt", token="synthetic", projects_dir="projects",
                   repos=dict(away="projects/bot-away"), synthetic_session_checkouts=True,
                   closed_tasks=dict.fromkeys(CASES, True), synthetic_session_archives=True,
                   url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_session_departures=dict(apply=True, held=[], low_space=dict(target_payload_bytes=512)))
        settings = root / "runner.json"
        args = ["--root", root, "--binary", binary]
        state = root / "state-interrupt"
        paths = {}
        for key in CASES:
            rel = f"sessions/bot-away/{key}"
            spec = dict(link_id=f"session-away-{key}", branch=f"rattle-session/away/{key}", path=rel)
            settings.write_text(json.dumps(dict(cfg, bot="away", task=key, worktrees=dict(away=spec))))
            subprocess.run([sys.executable, supervisor, *args, "worktree", "add", "away"], timeout=10,
                           capture_output=True, check=True)
            path = paths[key] = root / "projects" / rel
            (path / "draft").write_text("index-" + key)
            git(root, rel, "add", "--", "draft")
            (path / "draft").write_text("loose-" + key)
        info = (base / ".git").stat()
        (base / ".git/rattle-archive").write_text(json.dumps(dict(
            runner="interrupt", bot="away", admin=f"{info.st_dev}-{info.st_ino}", tasks=dict.fromkeys(CASES, seed))))
        settings.write_text(json.dumps(cfg))
        hub.started, hub.reads, hub.asked = threading.Event(), 0, False
        threading.Thread(target=hub.serve_forever, daemon=True).start()

        def receipt(key):
            return json.loads((state / f"session-archive-4-away-{key}.json").read_text())

        ids = {}
        for key in (*CASES, None):
            # Simulate the next idle eligibility window, including if Git
            # refreshed the index timestamp during a previous inspection.
            for i, path in enumerate(paths.values()):
                admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
                for item in (path, admin / "index", admin / "logs/HEAD"):
                    os.utime(item, (1000 + i, 1000 + i))
            if key:
                pause = root / ("pause-" + key)
                pause.touch()
            runner = subprocess.Popen([sys.executable, __file__, *args, "run"], stdout=subprocess.DEVNULL)
            try:
                goal = root / ("reached-" + key) if key else state / "departures.json"
                deadline = time.monotonic() + 12
                while not goal.exists():
                    assert runner.poll() is None and time.monotonic() < deadline, (key, runner.poll(), hub.reads)
                    time.sleep(.02)
                if key:
                    crash(runner, Path(binary).resolve())
                    pause.unlink()
                    record = receipt(key)
                    assert record["phase"] == "pending"
                    ids[key] = record["object"]
                    if key == "edited":
                        (paths[key] / "draft").write_text("newer edit")
                    if key == "occupied":
                        git(root, base.name, "update-ref", PREFIX + key, seed, "0" * 40)
                else:
                    runner.terminate()
                    assert runner.wait(timeout=10) == 0
            finally:
                if runner.poll() is None:
                    runner.terminate()
                    runner.wait(timeout=12)
        hub.shutdown()
        assert (root / "created").read_text().splitlines() == list(CASES)
        assert json.loads((state / "departures.json").read_text()) == []
        for key in CASES:
            record = receipt(key)
            assert record["object"] == ids[key]
            ref = PREFIX + key
            if key in ("before", "after"):
                assert record["phase"] == "confirmed"
                assert git(root, base.name, "rev-parse", ref).strip() == ids[key]
                assert git(root, base.name, "show", ref + "^2:draft") == "index-" + key
                assert git(root, base.name, "show", ref + ":draft") == "loose-" + key
            else:
                assert record["phase"] == "pending"
                if key == "occupied":
                    assert git(root, base.name, "rev-parse", ref).strip() == seed
                else:
                    assert not git(root, base.name, "for-each-ref", ref)
            assert git(root, f"sessions/bot-away/{key}", "show", ":draft") == "index-" + key
            assert (paths[key] / "draft").read_text() == ("newer edit" if key == "edited" else "loose-" + key)
    print("archive interruption before and after ref creation, changed draft and competing ref retained")


if __name__ == "__main__":
    sys.exit(wrapped())
