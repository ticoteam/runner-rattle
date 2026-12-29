"""Linux fixtures for the supervisor's owned Git command pipeline."""
import os
import json
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from supervisor import Processes, git_capture


def observed(root, binary, request, before_reply, before_action=None):
    """Run the fixture once, interleaving a local editor at known I/O boundaries."""
    host = Processes(root)
    (root / "repository-fixture.json").write_text(json.dumps(request))
    runner = subprocess.Popen([binary, "--repositories-git"], cwd=root, env=host.env,
                              text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    host.caller = runner
    try:
        for _ in range(64):
            assert select.select([runner.stdout], [], [], 8)[0]
            line = runner.stdout.readline()
            if not line.startswith("@"):
                row = json.loads(line)["rows"][0]
                assert runner.wait(timeout=5) == 0
                return row
            op = json.loads(line[1:])
            assert op["op"] in ("sha256", "git")
            if before_action is not None:
                before_action(op)
            reply = host.action(op)
            before_reply(op, host.env)
            runner.stdin.write(json.dumps(reply) + "\n")
            runner.stdin.flush()
        raise AssertionError("too many fixture requests")
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait(timeout=5)
        runner.stdin.close()
        runner.stdout.close()
        host.writer.close()


def start(root, program):
    return subprocess.Popen([sys.executable, "-I", "-c", program], cwd=root,
                            env=dict(PATH="/usr/bin:/bin", HOME=str(root)),
                            start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def capture(root):
    proc = start(root, """
import sys
sys.stderr.buffer.write(b'x' * 300000)
sys.stdout.buffer.write(b'0123456789')
""")
    assert git_capture(proc, lambda: False, 5, 10, 10) == (0, b'0123456789', b'x'*10)
    proc = start(root, """
from pathlib import Path
import sys
sys.stdout.buffer.write(b'y' * 300000)
sys.stdout.flush()
Path("drained").touch()
""")
    try:
        git_capture(proc, lambda: False, 5, 10, 10)
        raise AssertionError("partial Git output accepted")
    except ValueError as error:
        assert "too large" in str(error)
    assert proc.returncode == 0 and (root / "drained").exists()


def probes(root, binary):
    """Inject a slow or noisy rev-parse using only the fixture's I/O protocol."""
    host = Processes(root)
    (root / "repository-fixture.json").write_text(json.dumps(dict(op="probe", candidate="other")))
    try:
        for target in ("other", "protected", "flood"):
            runner = subprocess.Popen([binary, "--repositories-git"], cwd=root, env=host.env,
                                      text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            try:
                invoked = False
                for _ in range(3):
                    assert select.select([runner.stdout], [], [], 6)[0]
                    line = runner.stdout.readline()
                    if not line.startswith("@"):
                        result = json.loads(line)
                        assert invoked and result == ({"safe": True} if target == "flood"
                                                      else {"error": "TimeoutExpired"}), result
                        break
                    request = json.loads(line[1:])
                    assert request["op"] == "git" and request["args"][0] == "rev-parse"
                    path = request["cwd"]
                    assert path in ("repository-fixture/other", "repository-fixture/protected")
                    if target == path.split("/")[1]:
                        invoked = True
                        try:
                            git_capture(start(root, "import time; time.sleep(15)"), lambda: False, .03)
                            raise AssertionError("slow Git probe accepted")
                        except subprocess.TimeoutExpired as error:
                            response = dict(error=type(error).__name__)
                    else:
                        response = host.action(request)
                        if target == "flood":
                            invoked = True
                            code, data, errors = git_capture(start(root,
                                "import sys; sys.stderr.buffer.write(b'x' * 1300000); "
                                "sys.stdout.write(" + repr(response["text"]) + ")"), lambda: False, 5)
                            assert code == 0 and len(errors) == 1 << 20
                            response = dict(text=data.decode())
                    runner.stdin.write(json.dumps(response) + "\n")
                    runner.stdin.flush()
                else:
                    raise AssertionError("missing probe result")
                assert runner.wait(timeout=5) == 0
            finally:
                if runner.poll() is None:
                    runner.kill()
                    runner.wait(timeout=5)
                runner.stdin.close()
                runner.stdout.close()
    finally:
        host.writer.close()


HELPER = """
from pathlib import Path
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path("started").touch()
time.sleep(25)
"""
LEADER = """
from pathlib import Path
import signal, subprocess, sys, time
lock = Path("fixture.lock")
lock.touch()
def clean(*_):
    lock.unlink()
    sys.exit(0)
signal.signal(signal.SIGTERM, clean)
helper = subprocess.Popen([sys.executable, "-I", "-c", %r])
while not Path("started").exists():
    time.sleep(.01)
Path("child").write_text(str(helper.pid))
Path("ready").touch()
time.sleep(25)
""" % HELPER


def cleanup(root, abandon):
    root.mkdir()
    proc = start(root, LEADER)
    try:
        deadline = time.monotonic() + 5
        while not (root / "ready").exists():
            assert time.monotonic() < deadline
            time.sleep(.01)
        child = int((root / "child").read_text())
        assert os.getpgid(child) == proc.pid
        handle = os.pidfd_open(child)
        try:
            assert not select.select([handle], [], [], 0)[0]
            expected = InterruptedError if abandon else subprocess.TimeoutExpired
            try:
                git_capture(proc, lambda: abandon, .1)
                raise AssertionError("unfinished command accepted")
            except expected:
                pass
            assert proc.returncode == 0 and not (root / "fixture.lock").exists()
            assert select.select([handle], [], [], 2)[0] == [handle]
        finally:
            os.close(handle)
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=3)


def exercise(root, work):
    capture(root)
    cleanup(work / "timeout", False)
    cleanup(work / "abandoned", True)
    host = Processes(root)
    try:
        assert host.env == dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(root),
                                TICO_SYNTHETIC="1", GIT_CONFIG_NOSYSTEM="1",
                                GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0",
                                GIT_ALLOW_PROTOCOL="file")
        host.stopping = True
        reply = host.action(dict(op="git", args=["status"], cwd="repository-fixture"))
        assert reply == dict(error="fixture stopped")
    finally:
        host.writer.close()
