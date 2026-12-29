"""Synthetic Linux Claude-parent status and process cleanup."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

assert __debug__ and os.environ["GITHUB_ACTIONS"] == "true"
HOST = Path(__file__).resolve().parents[2] / "supervisor.py"
BINARY = Path(sys.argv[1]).resolve()
FAKE = """
import os, pathlib, signal, subprocess, sys, time
root = pathlib.Path(os.environ["HOME"])
mode = sys.argv[1]
if mode == "child":
    parent = int(sys.argv[2])
    (root/"child").write_text(str(os.getpid()))
    if sys.argv[3] == "keep":
        while os.getppid() == parent:
            time.sleep(.01)
        time.sleep(.2)
        (root/"kept").touch()
        sys.exit(7)
    time.sleep(30)
    sys.exit(8)
assert (root/"fixture-reap.status").read_text().splitlines()[0] == f"claude {os.getpid()}"
if mode in ("keep", "orphan"):
    orphan = subprocess.Popen([sys.executable, "-I", __file__, "child", str(os.getpid()), mode],
                              start_new_session=True)
    while not (root/"child").exists():
        time.sleep(.01)
if mode == "term":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(23))
if mode == "int":
    signal.signal(signal.SIGINT, lambda *_: sys.exit(24))
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
(root/"ready").touch()
if mode in ("normal", "orphan"):
    sys.exit(12)
time.sleep(30)
"""


def run(root, mode, sig, expected):
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(FAKE)
    args = [sys.executable, HOST, "--root", root, "--binary", BINARY,
            "--reap", "fixture-reap.status", "--", "claude", mode]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 7
        while not (root / "ready").exists():
            assert proc.poll() is None and time.monotonic() < until, mode
            time.sleep(.01)
        if sig is not None:
            proc.send_signal(sig)
        assert proc.wait(timeout=7) == expected, (mode, proc.returncode)
        header, *rows = (root / "fixture-reap.status").read_text().splitlines()
        kind, leader = header.split()
        assert kind == "claude"
        results = {pid: int(code) for pid, code in (row.split() for row in rows)}
        assert results[leader] == (-9 if expected == 137 else expected), mode
        if mode in ("orphan", "keep"):
            child = (root / "child").read_text()
            assert results[child] == (7 if mode == "keep" else -9)
            assert (root / "kept").exists() == (mode == "keep")
        assert len(results) == len(rows)
        assert not any(Path(f"/proc/{pid}").exists() for pid in results)
        print("fixture reaping passed", mode, flush=True)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=6)


for mode, sig, expected in (("normal", None, 12), ("orphan", None, 12),
                            ("term", signal.SIGTERM, 23), ("int", signal.SIGINT, 24),
                            ("keep", signal.SIGUSR1, 137), ("stubborn", signal.SIGTERM, 137)):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        run(Path(tmp), mode, sig, expected)


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
    root = Path(tmp)
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(FAKE)
    (root / "fixture-reap.status").symlink_to(root / "not-created")
    for path, program in (("fixture-reap.status", "claude"), ("unapproved", "claude"),
                          ("fixture-reap.status", "other")):
        args = [sys.executable, HOST, "--root", root, "--binary", BINARY,
                "--reap", path, "--", program, "normal"]
        assert subprocess.run(args, timeout=6).returncode == 2
    assert not (root/"not-created").exists() and not (root/"ready").exists()
