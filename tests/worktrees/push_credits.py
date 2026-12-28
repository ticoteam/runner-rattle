"""Measure attribution through real local pushes, a managed turn and outbox retries."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

from copy_retry import Fixture
from lanes import Endpoint, PI


class Handler(Endpoint):
    def do_GET(self):
        hub = self.server
        if "/runners/desired?" in self.path:
            grant = hub.enabled
            self.answer(dict(features=dict(run_pushes=grant)))
            hub.answers.append(grant)
            return
        if self.path.endswith("/runners/me/worktrees"):
            hub.listings += 1
            own = dict(hub.link, owner="bot:pi")
            rows = [dict(own, task_id="different"), dict(own, owner="bot:elsewhere")]
            if hub.case not in ("unrelated", "claim"):
                rows += [own, own]
            return self.answer(dict(worktrees=rows))
        self.answer([] if self.path.endswith("/assignments") else {})

    def do_POST(self):
        hub = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, start_places=True))
        if self.path.endswith("/jobs/claim") and not hub.sent and len(hub.answers) >= 2:
            hub.sent = True
            links = [hub.link, hub.link] if hub.case in ("claim", "off", "both", "empty", "absent", "named") else []
            return self.answer(dict(attempt=dict(id="turn", bot="pi", task=dict(id="mine"), lane="task:mine",
                prompt="fixture count", config=dict(runtime="claude" if hub.case == "absent" else "pi"),
                worktrees=links, lease_seconds=90, start_reserved=True, start_reservation_seconds=90)))
        if self.path.endswith("/start-place"):
            return self.answer(dict(reserved=True))
        if self.path.endswith("/renew"):
            return self.answer(dict(lease_seconds=90))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=json.loads(raw)["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            if hub.case == "both" and not hub.posts:
                # Lose the first receipt and perform another real push before
                # closing the connection. Later attempts must replay the bytes.
                hub.enabled = False
                push(hub.fixture, "third")
                hub.posts.append((self.headers.get("Idempotency-Key"), raw))
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            hub.posts.append((self.headers.get("Idempotency-Key"), raw))
            self.answer({})
            hub.done.set()
            return
        self.answer({})


def prepare(f):
    for name in ("mine", "theirs"):
        f.call(name, "add")
    peer, other = f.root / "peer.git", f.root / "other"
    f.git(f.root, "init", "-q", "--bare", "-b", "main", str(peer))
    f.git(f.base, "remote", "add", "origin", str(peer))
    f.git(f.base, "push", "-q", "origin", "main")
    f.git(f.root, "clone", "-q", "--no-local", str(peer), str(other))
    return other


def push(f, label):
    revision = f.commit("mine", label)
    f.git(f.tree("mine"), "push", "-q", "origin", "HEAD")
    return revision


def updates(f, ref):
    rows = f.git(f.base, "reflog", "show", "--format=%H %gs", "refs/remotes/origin/" + ref)
    return [line.split()[0] for line in rows.splitlines() if line.endswith(" update by push")]


def drive(f, other, empty):
    sibling = f.commit("theirs", "sibling")
    f.git(f.tree("theirs"), "push", "-q", "-u", "origin", "HEAD")
    f.git(f.tree("theirs"), "push", "-q", "origin", "HEAD:main")
    mine = f.tree("mine")
    f.git(mine, "branch", "-q", "--set-upstream-to=origin/main")
    f.git(other, "push", "-q", "origin", "HEAD:refs/heads/task/mine")
    f.git(mine, "fetch", "-q", "origin")
    assert sibling in updates(f, "main") and sibling in updates(f, "task/theirs")
    assert f.ref("refs/remotes/origin/task/mine") == f.seed and updates(f, "task/mine") == []
    if not empty:
        ids = [push(f, label) for label in ("one", "two")]
        assert updates(f, "task/mine") == ids[::-1]
        assert f.git(mine, "rev-parse", "--abbrev-ref", "@{u}") == "origin/main"


def case(binary, supervisor, name):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder,
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub):
        f = hub.fixture = Fixture(folder, binary)
        other = prepare(f)
        hub.case, hub.link, hub.sent = name, f.link("mine"), False
        hub.enabled = name not in ("both", "listed")
        hub.answers, hub.listings, hub.posts, hub.done = [], 0, [], threading.Event()
        (f.root / "fake").mkdir()
        (f.root / "fake/pi.py").write_text(PI)
        if name == "absent":
            drive(f, other, False)
        f.config(url=f"http://127.0.0.1:{hub.server_port}", synthetic_updates=True, update_poll_ms=100)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, supervisor, "--root", folder, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        deadline = time.monotonic() + 35

        def wait(ready):
            while not ready():
                assert proc.poll() is None and time.monotonic() < deadline, (name, hub.answers[-4:], hub.posts)
                time.sleep(.02)
        try:
            if name != "absent":
                wait(lambda: (f.root / "active").exists())
                drive(f, other, name == "empty")
                if name == "named":
                    f.git(f.tree("mine"), "push", "-q", "-u", "origin", "HEAD:refs/heads/team/task/mine")
                    assert len(updates(f, "team/task/mine")) == 1
                    assert f.git(f.tree("mine"), "rev-parse", "--abbrev-ref", "@{u}") == "origin/team/task/mine"
                seen = len(hub.answers)
                hub.enabled = name != "off"
                wait(lambda: len(hub.answers) >= seen + 3 and hub.answers[-2:] == [hub.enabled] * 2)
                (f.root / "release").touch()
            wait(hub.done.is_set)
            key, data = hub.posts[0]
            result = json.loads(data)
            if name != "absent":
                assert result["outcome"] == "completed", (name, result)
            else:
                assert result["outcome"] == "failed", result
            if name in ("claim", "listed", "both", "named"):
                expected = 3 if name == "named" else 2
                assert result.get("pushes") == [dict(path=hub.link["path"], count=expected)], (name, result)
                assert hub.listings > 0
            else:
                assert "pushes" not in result, (name, result)
            if name == "both":
                assert len(updates(f, "task/mine")) == 3
                assert key and hub.posts == [(key, data)] * 2, hub.posts
                assert hub.answers[-1] is False
        finally:
            proc.terminate()
            assert proc.wait(timeout=12) == 0
            hub.shutdown()
    print("task push credits", name, "passed", flush=True)


def exercise(binary, supervisor):
    for name in ("empty", "both", "listed", "claim", "named", "unrelated", "off", "absent"):
        case(binary, supervisor, name)
