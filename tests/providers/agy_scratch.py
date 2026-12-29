"""Private Antigravity check folders across completion, a killed runner and replaced entries.

Generated state, fake providers and a loopback hub only. The kept folder
without a lock differs from the pinned runner, which clears it.
"""
from contextlib import contextmanager
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

assert __debug__
binary = Path(sys.argv[1]).resolve()
tests = Path(__file__).resolve().parents[1]
supervisor = tests.parent / "supervisor.py"
crash = runpy.run_path(str(tests / "restart.py"))["crash"]


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        hub = self.server
        if self.path.endswith("/runners/assignments"):
            return self.reply([])
        if self.path.endswith("/runner-logins"):
            row = dict(id="check", synthetic=True, runtime="antigravity", kind="connect")
            return self.reply(dict(logins=[row] if hub.offer else []))
        self.reply({})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            hub.beat.set()
        elif self.path.endswith("/jobs/claim") and hub.queue:
            kind = hub.queue.pop(0)
            return self.reply(dict(attempt=dict(id=kind, bot=kind, prompt="temporary folder", lease_seconds=60,
                                                config=dict(runtime=kind))))
        elif self.path.endswith("/events"):
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/complete"):
            hub.completed.add(self.path.split("/")[-2])
        elif self.path.endswith("/runner-logins/check/report"):
            self.reply(dict(state=data["state"]))
            if data["state"] in ("done", "failed"):
                hub.verdict = data["state"]
                hub.done.set()
            return
        self.reply({})


LOGIN = r"""
from pathlib import Path
import json, os, sys
kind, runtime, profile = sys.argv[1:]
assert runtime == "antigravity" and not profile
root = Path(__file__).resolve().parents[1]
def emit(**body):
    print(json.dumps(dict(synthetic=True, **body)), flush=True)
if kind == "connect":
    assert "TICO_FIXTURE_AGY_SCRATCH" not in os.environ
    emit(verified=True, encoding=Path("fixture-format").read_text())
    sys.exit()
assert kind == "verify"
(root / "verify-started").touch()
scratch = Path(os.environ["TICO_FIXTURE_AGY_SCRATCH"])
assert scratch.parent == root / "state-scratch/agy-scratch" and scratch.name.startswith("check-")
assert scratch.stat().st_mode & 0o777 == 0o700 and not list(scratch.iterdir())
assert Path(str(scratch) + ".lock").stat().st_mode & 0o777 == 0o600
# A sign-in keeps the computer's temporary folder, not the disposable one.
assert os.environ["TMPDIR"] == str(root / "computer-tmp")
(scratch / "runtime/lib").mkdir(parents=True)
(scratch / "runtime/lib/blob").write_text("unpacked")
(scratch / "outside").symlink_to(root / "outside")
(scratch / "runtime/lib").chmod(0o500)
partial = root / "ready.writing"
partial.write_text(scratch.name)
partial.rename(root / "ready")
if (root / "hold").exists():
    sys.stdin.read()
    sys.exit()
for n in range(1, 4):
    assert json.loads(sys.stdin.readline())["id"] == n
    model = dict(id="model", type="select", options=[dict(value="gemini-demo")])
    emit(id=n, result=dict(sessionId="test", configOptions=[model]) if n == 3 else {})
assert not sys.stdin.read()
"""

# Both providers record the folder, use it from a shell and end early.
TURN = r"""
from pathlib import Path
import os, subprocess
name = Path(__file__).stem
temp = Path(os.environ["TMPDIR"])
subprocess.run(["/bin/sh", "-c", 'printf shell > "$TMPDIR/$1"', "sh", name + "-shell"], check=True)
(temp / name).write_text(str(temp))
raise SystemExit(3)
"""


def until(check, proc, label):
    end = time.monotonic() + 20
    while not check():
        assert proc.poll() is None and time.monotonic() < end, label
        time.sleep(.02)


@contextmanager
def fixture(offer=False, queue=()):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-agy-", dir="/tmp") as tmp:
        root = Path(tmp).resolve()
        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
            hub.offer, hub.queue, hub.completed, hub.verdict = offer, list(queue), set(), ""
            hub.beat, hub.done = threading.Event(), threading.Event()
            (root / "state-scratch").mkdir(mode=0o700)
            (root / "computer-tmp").mkdir(mode=0o700)
            (root / "outside").mkdir()
            (root / "outside/keep").write_text("theirs")
            (root / "fake").mkdir()
            (root / "fake/login.py").write_text(LOGIN)
            for name in ("antigravity", "claude"):
                (root / "fake" / (name + ".py")).write_text(TURN)
            config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="scratch", capacity=2)
            if offer:
                config.update(synthetic_accounts=True,
                              runtimes=dict(antigravity=dict(installed=True, authenticated="ready")))
            (root / "runner.json").write_text(json.dumps(config))
            thread = threading.Thread(target=hub.serve_forever, daemon=True)
            thread.start()
            try:
                yield root, hub
            finally:
                hub.shutdown()
                thread.join(timeout=5)


@contextmanager
def runner(root):
    proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            code = proc.wait(timeout=10)
            assert code == 0, ("runner exit", code)


def restart(root, hub):
    hub.beat.clear()
    with runner(root):
        assert hub.beat.wait(20), "startup did not reach the hub"


def sentinel(root):
    assert [p.name for p in (root / "outside").iterdir()] == ["keep"]
    assert (root / "outside/keep").read_text() == "theirs"


def finished():
    with fixture(offer=True) as (root, hub):
        base = root / "state-scratch/agy-scratch"
        with runner(root):
            assert hub.done.wait(20), "check did not settle"
        assert hub.verdict == "done"
        assert (root / "ready").read_text().startswith("check-")
        assert base.stat().st_mode & 0o777 == 0o711 and not list(base.iterdir())
        assert (root / "computer-tmp").is_dir()
        sentinel(root)
    print("PASS a completed check removes its own folder")


def leave(base, kind="run", text=None):
    """A folder and receipt as a killed owner would leave them."""
    folder = base / f"{kind}-{uuid4()}"
    folder.mkdir(mode=0o700)
    (folder / "blob").write_text(kind)
    lock = Path(str(folder) + ".lock")
    lock.touch(mode=0o600)
    lock.chmod(0o600)
    ids = [n for path in (base, lock, folder) for n in (path.stat().st_dev, path.stat().st_ino)]
    lock.write_text(" ".join(["agy-scratch-1", folder.name, *map(str, ids)]) if text is None else text)
    return folder, lock


def killed():
    with fixture(offer=True) as (root, hub):
        (root / "hold").touch()
        base = root / "state-scratch/agy-scratch"
        proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        try:
            until((root / "ready").exists, proc, "check did not start")
            crash(proc, binary)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
        hub.offer = False
        actual = base / (root / "ready").read_text()
        assert (actual / "runtime/lib/blob").read_text() == "unpacked"

        cleared = [(actual, Path(str(actual) + ".lock")), leave(base), leave(base, "login")]
        folder, lock = leave(base)
        (folder / "blob").unlink()
        folder.rmdir()
        cleared.append((folder, lock))
        folder, lock = leave(base, text="")
        (folder / "blob").unlink()
        cleared.append((folder, lock))

        kept = {}
        kept["unwritten"] = leave(base, text="")
        kept["foreign"] = leave(base, text="agy-scratch-1 someone else")
        kept["mode"] = leave(base)
        kept["mode"][1].chmod(0o644)
        kept["hard"] = leave(base)
        os.link(kept["hard"][1], root / "alias")
        kept["replaced"] = leave(base)
        kept["replaced"][0].rename(root / "moved")
        kept["replaced"][0].mkdir(mode=0o700)
        (kept["replaced"][0] / "blob").write_text("replacement")
        kept["copied"] = leave(base)
        lock = kept["copied"][1]
        lock.rename(root / "issued")
        lock.write_text((root / "issued").read_text())
        lock.chmod(0o600)
        old = base / "run-old"
        old.mkdir()
        (old / "blob").write_text("old")
        linked, lock = leave(base)
        (linked / "blob").unlink()
        linked.rmdir()
        linked.symlink_to(root / "outside")

        live, held = leave(base)
        with held.open() as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            restart(root, hub)
            for folder, lock in cleared:
                assert not folder.exists() and not lock.exists(), folder.name
            for case, (folder, lock) in kept.items():
                expected = "replacement" if case == "replaced" else "run"
                assert (folder / "blob").read_text() == expected and lock.exists(), case
            assert (old / "blob").read_text() == "old"
            assert linked.is_symlink()
            assert (live / "blob").read_text() == "run" and held.exists()
            sentinel(root)
        restart(root, hub)
        assert not live.exists() and not held.exists()
        assert all((folder / "blob").exists() for folder, _ in kept.values())
        sentinel(root)
    print("PASS startup clears only intact receipts with free locks")


def redirected():
    with fixture(offer=True) as (root, hub):
        base = root / "state-scratch/agy-scratch"
        base.symlink_to(root / "outside")
        with runner(root):
            assert hub.done.wait(20), "refused check did not settle"
        assert hub.verdict == "failed" and not (root / "verify-started").exists()
        assert base.is_symlink()
        sentinel(root)
    print("PASS a linked scratch root is neither used nor cleared")


def turns():
    with fixture(queue=("antigravity", "claude")) as (root, hub):
        temp = root / "computer-tmp"
        with runner(root) as proc:
            until(lambda: hub.completed == {"antigravity", "claude"}, proc, "turns did not settle")
        for name in ("antigravity", "claude"):
            assert (temp / name).read_text() == str(temp), name
            assert (temp / (name + "-shell")).read_text() == "shell", name
        assert not (root / "state-scratch/agy-scratch").exists()
    print("PASS turns and their shells keep the computer's temporary folder")


finished()
killed()
redirected()
turns()
