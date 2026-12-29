"""Approve one clean open session for local release and start it again at the same commit."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from capacity import PI, run
from lanes import git
from restart import Endpoint


class Review(Endpoint):
    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            return self.answer([dict(bot="cap", config=dict(runtime="pi"))])
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/me/session-tasks"):
            return self.answer(dict(sessions=[dict(row, owner="bot:cap", status="open",
                last_turn_at="2023-08-01T00:00:00Z") for row in body["sessions"]]))
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
          ThreadingHTTPServer(("127.0.0.1", 0), Review) as hub):
        root = Path(tmp)
        repo = root / "projects/bot-cap"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        (repo / "tracked").write_text("original\n")
        (repo / ".gitignore").write_text("drafts/\n")
        git(root, repo.name, "add", "--", "tracked", ".gitignore")
        git(root, repo.name, "commit", "-qm", "seed")
        head = git(root, repo.name, "rev-parse", "HEAD").strip()
        rootdir = root / "projects/sessions/bot-cap"
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI.replace("with (home /", 'assert (here / "tracked").is_file()\n    with (home /'))
        keys = ("clean", "edited", "draft", "ahead", "detached", "held", "recent", "wrong", "unlisted")
        cfg = dict(runner_id="idle", projects_dir="projects", token="synthetic", free_bytes=5 << 30,
                   synthetic_session_checkouts=True, repos=dict(cap="projects/bot-cap"),
                   closed_tasks=dict.fromkeys(keys, False))
        run(binary, supervisor, root, cfg, [("make-" + key, key, True) for key in keys])
        (rootdir / "edited/tracked").write_text("preserve\n")
        (rootdir / "draft/drafts").mkdir()
        (rootdir / "draft/drafts/local").write_text("unsaved")
        for key in ("ahead", "detached"):
            git(root, "sessions/bot-cap/" + key, "commit", "--allow-empty", "-qm", "unpublished")
        git(root, "sessions/bot-cap/detached", "checkout", "-q", "--detach", head)
        heads = {}
        for key in keys:
            heads[key] = git(root, repo.name, "rev-parse", "refs/heads/rattle-session/cap/" + key)
            path = rootdir / key
            admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
            if key != "recent":
                for file in (path, admin / "index", admin / "logs/HEAD"):
                    os.utime(file, (1000, 1000))
        approvals = {"cap/" + key: head for key in keys if key != "unlisted"}
        approvals["cap/wrong"] = "0" * 40
        cfg.update(url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_session_review=dict(low_disk=True, apply=True, now_s=1_800_000_000,
                       held=[dict(bot="cap", lane="task:held")], open_heads=approvals))
        settings = root / "runner.json"
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        # Unknown holds and a current main-lane holder block all of this
        # bot's checkouts. A task-specific hold protects the selected lane.
        for mode, held in (("unknown", None), ("busy", [dict(bot="cap", lane="main")]),
                           ("released", [dict(bot="cap", lane="task:held")])):
            cfg["runner_id"] = mode
            cfg["synthetic_session_review"]["held"] = held
            settings.write_text(json.dumps(cfg))
            report = root / ("state-" + mode) / "session-review.json"
            proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                    stdout=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 12
                while not report.exists():
                    assert proc.poll() is None and time.monotonic() < deadline, mode
                    time.sleep(.02)
                result = json.loads(report.read_text())
                assert result["removed"] == (["cap/clean"] if mode == "released" else []), result
            finally:
                proc.terminate()
                assert proc.wait(timeout=10) == 0
        hub.shutdown()
        assert not (rootdir / "clean").exists()
        assert all((rootdir / key).is_dir() for key in keys if key != "clean")
        assert (rootdir / "edited/tracked").read_text() == "preserve\n"
        assert (rootdir / "draft/drafts/local").read_text() == "unsaved"
        for key in keys:
            assert git(root, repo.name, "rev-parse", "refs/heads/rattle-session/cap/" + key) == heads[key]
        del cfg["synthetic_session_review"]
        run(binary, supervisor, root, cfg, [("new-turn", "clean", True)])
        assert (root / "visits").read_text().splitlines() == [*keys, "clean"]
        assert git(root, "sessions/bot-cap/clean", "rev-parse", "HEAD").strip() == head
        assert (rootdir / "clean/tracked").read_text() == "original\n"
        registration = json.loads((root / "projects/.rattle-worktrees/5-clean-3-cap.json").read_text())
        assert registration["checkout_state"] == "ready" and "idle_target" not in registration
    print("approved idle open checkout released and reopened at the same commit, occupied and ambiguous cases held")
