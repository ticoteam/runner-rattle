"""Loopback page boundaries, retention and ordering for generated session trees."""
import datetime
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

NOW = 1_800_000_000


def describe(key):
    options = {
        "t1200": ("done", "", 900000),
        "t0199": ("closed", "", 600000),
        "t0800": ("done", "", 300000),
        "t0001": ("closed", "", 1),
        "t0003": ("declined", "", 700000),
        "t0004": ("open", "bot:other", 86400),
        "t0006": ("snoozed", "bot:qa", 90000),
        "t0300": ("open", "bot:qa", 300000),
        "t0600": ("open", "bot:other", 200000),
        "t0602": ("open", "", 900000),
        "t0970": ("open", "bot:other", 86399),
    }
    if key == "t0601":
        return dict(status="done")
    if key not in options:
        return dict(status="open")
    status, owner, age = options[key]
    when = datetime.datetime.fromtimestamp(NOW - age, datetime.timezone.utc).isoformat()
    return dict(status=status, owner=owner, last_turn_at=when)


class Queries(Endpoint):
    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/runners/me/session-tasks"):
            requested = body["sessions"]
            hub.keys.extend(requested)
            hub.pages.append(len(requested))
            assert (hub.directory / "t0001/.git").is_file()
            rows = [dict(key, **describe(key["task"])) for key in requested]
            if hub.malformed and len(hub.pages) == 2:
                rows[-1] = rows[0]
            return self.answer(dict(sessions=rows))
        self.answer({})


def exercise(binary, supervisor):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        root = Path(tmp)
        (root / "projects/source").mkdir(parents=True)
        git(root, "source", "init", "-q", "-b", "main")
        git(root, "source", "commit", "--allow-empty", "-qm", "seed")
        cfg = dict(projects_dir="projects", runner_id="review", bot="qa", token="synthetic",
                   repos={"qa": "projects/source"}, synthetic_session_checkouts=True,
                   synthetic_session_review=dict(low_disk=True, now_s=NOW, apply=True,
                                                 held=[dict(bot="qa", lane="task:t0003")]),
                   closed_tasks=dict.fromkeys(["t1200", "t0001", "t0199"], True))
        cli = [sys.executable, supervisor, "--root", root, "--binary", binary]
        directory = root / "projects/sessions/bot-qa"
        settings = root / "runner.json"
        for task in cfg["closed_tasks"]:
            spec = dict(link_id=f"session-qa-{task}", branch=f"rattle-session/qa/{task}",
                        path=f"sessions/bot-qa/{task}")
            settings.write_text(json.dumps(dict(cfg, task=task, worktrees=dict(qa=spec))))
            process = subprocess.run(cli + ["worktree", "add", "qa"], timeout=15, capture_output=True)
            assert process.returncode == 0, task
        (directory / "t0199/loose").write_text("keep local work")
        for i in range(1201):
            (directory / f"t{i:04d}").mkdir(exist_ok=True)
        (directory / "alias").symlink_to(directory / "t1200", target_is_directory=True)
        for malformed in [True, False]:
            with ThreadingHTTPServer(("127.0.0.1", 0), Queries) as hub:
                hub.directory, hub.malformed = directory, malformed
                hub.pages, hub.keys = [], []
                runner = "badpage" if malformed else "review"
                settings.write_text(json.dumps(dict(cfg, runner_id=runner,
                    url=f"http://127.0.0.1:{hub.server_port}")))
                threading.Thread(target=hub.serve_forever, daemon=True).start()
                proc = subprocess.Popen(cli + ["run"], stdout=subprocess.DEVNULL)
                try:
                    report = root / f"state-{runner}/session-review.json"
                    deadline = time.monotonic() + 18
                    while not report.exists():
                        assert proc.poll() is None and time.monotonic() < deadline, hub.pages
                        time.sleep(.03)
                    result = json.loads(report.read_text())
                    assert result["folders"] == 1201
                    assert hub.keys == [dict(bot="qa", task=f"t{i:04d}") for i in range(len(hub.keys))]
                    if malformed:
                        assert hub.pages == [500, 500] and result.get("error")
                        assert all((directory / task / ".git").exists() for task in cfg["closed_tasks"])
                    else:
                        assert hub.pages == [500, 500, 201]
                        assert result["eligible"] == ["qa/t1200", "qa/t0199", "qa/t0800", "qa/t0001",
                                                      "qa/t0600", "qa/t0004", "qa/t0300", "qa/t0006"]
                        assert result["removed"] == ["qa/t1200", "qa/t0001"]
                        assert not (directory / "t1200").exists() and not (directory / "t0001").exists()
                        assert (directory / "t0199/loose").read_text() == "keep local work"
                        assert (directory / "alias").is_symlink()
                        assert all((directory / x).is_dir() for x in ["t0800", "t0003", "t0600"])
                finally:
                    proc.terminate()
                    assert proc.wait(timeout=10) == 0
                    hub.shutdown()
    print("three-page low-space review and registered session retention passed")
