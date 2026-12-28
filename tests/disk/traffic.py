"""Exercise synthetic volume snapshots through the normal loopback runner."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from contract import Schema
from restart import Endpoint

assert __debug__
BINARY = str(Path(sys.argv[1]).resolve())
ROOT = Path(sys.argv[2]) / "contracts/runner"
REQUEST = Schema(ROOT / "requests.json")
HEARTBEAT = json.loads((ROOT / "wire.json").read_text())["endpoints"]["heartbeat"]["request"]
GB = 1024**3


class Hub(Endpoint):
    def do_GET(self):
        if self.server.session and self.path.endswith("/runners/assignments"):
            return self.answer([dict(bot="cap", config=dict(runtime="pi"))])
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/me/session-tasks"):
            hub.reviews += 1
            if hub.session == "revised":
                hub.snapshot.write_text("{}")
            return self.answer(dict(sessions=[dict(row, owner="bot:cap", status="open",
                last_turn_at="2023-08-01T00:00:00Z") for row in body["sessions"]]))
        if self.path.endswith("/runners/heartbeat"):
            hub.beats.append(body)
            self.answer(dict(turns_at_once=1))
            report = body["readiness"].get("disk_cleanup")
            if report and (hub.session != "low" or report["freed_bytes"]):
                hub.ready.set()
        else:
            self.answer({})


def run(root, request, config, session=""):
    disk = root / "disk-fixture"
    disk.mkdir(exist_ok=True)
    (disk / ".synthetic").write_text("disposable-disk-fixture-v1")
    (disk / "request.json").write_text(json.dumps(dict(request, recheck=request)))
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        hub.session, hub.reviews, hub.snapshot = session, 0, disk / "request.json"
        hub.beats, hub.ready = [], threading.Event()
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", runner_id=session or "runner",
                   projects_dir="projects", synthetic_disk=True, **config)
        (root / "runner.json").write_text(json.dumps(cfg))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, "supervisor.py", "--root", root,
                                 "--binary", BINARY, "run"], stdout=subprocess.DEVNULL)
        try:
            if not hub.ready.wait(15):
                result = root / ("state-" + session) / "session-review.json"
                review = json.loads(result.read_text()) if result.is_file() else {}
                totals = [b["readiness"].get("disk_cleanup", {}).get("freed_bytes") for b in hub.beats]
                raise AssertionError((session, proc.poll(), totals, hub.reviews, review.get("folders"),
                                      len(review.get("eligible", [])), len(review.get("removed", [])),
                                      review.get("decisions", [])))
            if session == "revised":
                deadline = time.monotonic() + 10
                result = root / "state-revised/session-review.json"
                while not result.exists():
                    assert proc.poll() is None and time.monotonic() < deadline
                    time.sleep(.02)
                assert json.loads(result.read_text())["removed"] == []
            if session == "enough":
                time.sleep(.3)
        finally:
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
        for beat in hub.beats:
            REQUEST.check(HEARTBEAT, beat)
        assert hub.reviews == int(session in ("low", "revised"))
        return hub.beats[-1]["readiness"]["disk_cleanup"]


def sample(name, device):
    return dict(name=name, device=device, free_before_bytes=GB, free_after_bytes=GB + device)


def exercise():
    volume = dict(op="apply", total_bytes=100*GB, free_bytes=GB, now=int(time.time()),
                  held=[], mounts=[], keep=[], assigned=[], worktrees=[])
    workspace = dict(sample("workspace", 1), free_after_bytes=20*GB)
    temp = sample("tmp", 4)
    home = sample("home", 2)
    docker = sample("docker", 5)
    for rows, expected, compact in [
        ([docker, temp, sample("tmp", 5), home, workspace], [workspace, home, temp, docker], False),
        ([workspace, sample("home", 1), sample("tmp", 1), temp, sample("docker", 4)], [workspace, temp], False),
        ([workspace, dict(home, free_after_bytes=None), sample("tmp", 2), dict(temp, device=-2),
          dict(temp, free_before_bytes="500"), sample("unknown", 6), docker], [workspace, docker], False),
        ([workspace, home, temp, docker], [], True),
        ([workspace] * 65, [], False),
    ]:
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
            report = run(Path(directory), dict(volume, volume_samples=rows), dict(compact_disk=compact))
            assert report["free_before_bytes"] == GB and report["freed_bytes"] == 0
            assert report["free_after_bytes"] == (20*GB if len(rows) <= 64 else GB)
            assert report["still_low"] == (len(rows) > 64)
            if expected:
                assert report["volumes"] == [{k: v for k, v in row.items() if k != "device"} for row in expected]
            else:
                assert "volumes" not in report
    print("disk heartbeat contract, shared devices, missing observations and compact projection passed")


def sessions():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worktrees"))
    from capacity import PI, run as start
    from lanes import git
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        root = Path(directory)
        repo = root / "projects/bot-cap"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        (repo / "tracked").write_bytes(b"fixture\n")
        git(root, repo.name, "add", "--", "tracked")
        git(root, repo.name, "commit", "-qm", "seed")
        head = git(root, repo.name, "rev-parse", "HEAD").strip()
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        keys = ("first", "second")
        cfg = dict(synthetic_session_checkouts=True, repos=dict(cap="projects/bot-cap"),
                   closed_tasks=dict.fromkeys(keys, False))
        seed = dict(cfg, runner_id="create", projects_dir="projects", token="synthetic", free_bytes=5*GB)
        start(BINARY, "supervisor.py", root, seed, [("seed-" + name, name, True) for name in keys])
        sessions = root / "projects/sessions/bot-cap"
        for key in keys:
            path = sessions / key
            admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
            for entry in (path, admin / "index", admin / "logs/HEAD"):
                os.utime(entry, (1000, 1000))
        cfg["synthetic_session_review"] = dict(low_disk=True, apply=True, now_s=1_800_000_000,
            disk_budget=True, held=[], open_heads={"cap/" + key: head for key in keys})
        low = 100*GB // 100 * 15
        target = low + 5*GB
        for mode in ("enough", "revised", "low"):
            # A stale request must fail before even a read-only Git status
            # command can refresh either checkout's index.
            for key in keys:
                path = sessions / key
                admin = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
                assert all(f.stat().st_mtime == 1000 for f in (path, admin / "index", admin / "logs/HEAD")), mode
            after = target if mode == "enough" else target-4096
            volume = dict(op="apply", total_bytes=100*GB, free_bytes=GB, now=int(time.time()),
                          held=[], mounts=[], keep=[], assigned=[], worktrees=[],
                          volume_samples=[dict(sample("workspace", 1), free_after_bytes=after)],
                          idle_free_samples=[target, target+4096])
            report = run(root, volume, cfg, session=mode)
            assert report["volumes"][0]["free_after_bytes"] == report["free_after_bytes"]
            assert report["low_bytes"] == low and not report["still_low"]
            if mode == "low":
                assert report["classes"] == [dict(kind="idle_session_worktree", bytes=8,
                                                  count=1, reclaimed_bytes=4096)]
                assert report["freed_bytes"] == 8 and report["free_after_bytes"] == target
                assert not (sessions / "first").exists()
            else:
                assert report["freed_bytes"] == 0 and report["free_after_bytes"] == after
                assert (sessions / "first/tracked").read_bytes() == b"fixture\n"
            assert (sessions / "second/tracked").read_bytes() == b"fixture\n"
            for key in keys:
                assert git(root, repo.name, "rev-parse", "refs/heads/rattle-session/cap/" + key).strip() == head
    print("disk heartbeat stopped at first sufficient sample and retained checkouts on revised evidence")


def mixed_reclamation():
    """Keep real drafts on disk while unlinking two eligible Git worktrees."""
    from capacity import PI, run as start
    from lanes import git
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        root = Path(directory)
        repo = root / "projects/bot-cap"
        repo.mkdir(parents=True)
        git(root, repo.name, "init", "-q", "-b", "main")
        data = b"regular fixture\n" * 4096
        (repo / "tracked").write_bytes(data)
        git(root, repo.name, "add", "--", "tracked")
        git(root, repo.name, "commit", "-qm", "base")
        seed = git(root, repo.name, "rev-parse", "HEAD").strip()
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        keys = ("draft", "history", "unused-a", "unused-b")
        config = dict(synthetic_session_checkouts=True, repos=dict(cap="projects/bot-cap"),
                      closed_tasks=dict.fromkeys(keys, False))
        create = dict(config, runner_id="create", projects_dir="projects", token="synthetic", free_bytes=5*GB)
        start(BINARY, "supervisor.py", root, create, [("initial-" + k, k, True) for k in keys])
        parent = root / "projects/sessions/bot-cap"
        draft, history = parent / "draft", parent / "history"
        (draft / "tracked").write_text("staged notes\n")
        git(root, "sessions/bot-cap/draft", "add", "tracked")
        (draft / "tracked").write_bytes(b"later draft\x00\n")
        (draft / "loose").write_bytes(b"loose notes\n")
        (history / "tracked").write_text("unpublished\n")
        git(root, "sessions/bot-cap/history", "commit", "-qam", "local only")
        unpublished = git(root, "sessions/bot-cap/history", "rev-parse", "HEAD").strip()
        assert unpublished != seed
        admins, blocks = {}, 0
        for name in keys:
            path = parent / name
            admins[name] = Path((path / ".git").read_text().strip().removeprefix("gitdir: "))
            for entry in (path, admins[name] / "index", admins[name] / "logs/HEAD"):
                os.utime(entry, (1000, 1000))
            if name.startswith("unused"):
                info = (path / "tracked").stat()
                assert info.st_nlink == 1 and info.st_size == len(data)
                blocks += info.st_blocks
        config["synthetic_session_review"] = dict(low_disk=True, apply=True, now_s=1_800_000_000,
            disk_budget=True, held=[], open_heads={"cap/" + key: seed for key in keys})
        target = 20*GB
        request = dict(op="apply", total_bytes=100*GB, free_bytes=GB, now=int(time.time()),
                       held=[], mounts=[], keep=[], assigned=[], worktrees=[],
                       volume_samples=[dict(sample("workspace", 1), free_after_bytes=target-8192)],
                       idle_free_samples=[target-4096, target])
        result = run(root, request, config, session="low")
        assert result["freed_bytes"] == 2*len(data), result
        assert result["classes"] == [dict(kind="idle_session_worktree", bytes=2*len(data),
                                          count=2, reclaimed_bytes=8192)], result
        for name in keys:
            branch = "refs/heads/rattle-session/cap/" + name
            expected = unpublished if name == "history" else seed
            assert git(root, repo.name, "rev-parse", branch).strip() == expected
            present = name in ("draft", "history")
            assert (parent / name).exists() == present and admins[name].exists() == present
        assert git(root, "sessions/bot-cap/draft", "show", ":tracked") == "staged notes\n"
        assert (draft / "tracked").read_bytes() == b"later draft\x00\n"
        assert (draft / "loose").read_bytes() == b"loose notes\n"
        assert (history / "tracked").read_text() == "unpublished\n"
        assert git(root, repo.name, "show", unpublished + ":tracked") == "unpublished\n"
        print("two linked directories and registrations removed, retained drafts and local commit",
              dict(logical_bytes=2*len(data), allocated_before=512*blocks, simulated_free_delta=8192))
        start(BINARY, "supervisor.py", root, create, [("restored", "unused-a", True)])
        assert (parent / "unused-a/tracked").read_bytes() == data
        assert not (parent / "unused-b").exists()


if __name__ == "__main__":
    exercise()
    sessions()
    mixed_reclamation()
    import urgent
    urgent.exercise(BINARY, REQUEST, HEARTBEAT)
