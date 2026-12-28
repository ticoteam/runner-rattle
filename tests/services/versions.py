"""Printed versions from synthetic CLIs behind a launcher's own output.

Synthetic counterpart of cli_contract.rs:331 at c4cf6bd1. A fake child returns
fixed text for each runtime. No installed CLI is looked up or started. These
cases say how Rattle reads the text, not what a released CLI prints.
"""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
KINDS = ("antigravity", "claude", "codex")
# The text a wrapper adds. It must never leave the computer when the CLI's own
# line is found or when longer output names no version of the CLI.
MARK = "samplewrap"

TOOL = """
import json, sys
from pathlib import Path
op, kind, label = sys.argv[1:]
assert (op, label) == ("probe", "demo")
with open("calls.txt", "a") as calls:
    calls.write(kind + "\\n")
version = json.loads(Path("printed.json").read_text())[kind]
print(json.dumps(dict(synthetic=True, installed=True, authenticated="unknown", version=version)))
"""

# For each case, what each fake prints and what the runner should report.
CASES = {
    "raw": dict(
        antigravity=("1.5.16", "1.5.16"),
        claude=("2.1.354 (Claude Code)", "2.1.354 (Claude Code)"),
        codex=("codex-cli 0.163.0\n", "codex-cli 0.163.0")),
    "raw-foreign": dict(
        antigravity=("v1.5.16", "v1.5.16"),
        claude=("wrapper 2.1.999", "wrapper 2.1.999"),
        codex=("npx 10.9.2", "npx 10.9.2")),
    "wrapped": dict(
        antigravity=("samplewrap 3.0.1\n1.5.16\n", "1.5.16"),
        claude=("samplewrap 2.30.0\n2.1.300 (Claude Code)\n", "2.1.300 (Claude Code)"),
        codex=("samplewrap 10.9.2\ncodex-cli 0.163.0\n", "codex-cli 0.163.0")),
    "trailing": dict(
        antigravity=("1.5.16\r\nsamplewrap 9.9.9 is available\r\n", "1.5.16"),
        claude=("2.1.300-rc.1 (Claude Code)\r\nsamplewrap 9.9.9\r\n", "2.1.300-rc.1 (Claude Code)"),
        codex=("codex-cli 0.164.0-alpha.2\r\nsamplewrap 9.9.9\r\n", "codex-cli 0.164.0-alpha.2")),
    # The launcher's number would pass each minimum. The CLI's own does not.
    "old": dict(
        antigravity=("samplewrap 9.9.9\n1.5.14", "1.5.14"),
        claude=("samplewrap 9.9.9\n2.1.70 (Claude Code)", "2.1.70 (Claude Code)"),
        codex=("samplewrap 9.9.9\ncodex-cli 0.139.0", "codex-cli 0.139.0")),
    "foreign": dict(
        antigravity=("samplewrap 1.5.16\n10.9.2\n1.5.16", ""),
        claude=("samplewrap 2.1.300\nv2.1.300 (Claude Code)", ""),
        codex=("samplewrap 0.163.0\nneeds codex-cli 0.140.0 or newer", "")),
}


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([] if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            if self.reply({}):
                self.server.reports.append(body["readiness"])
            return
        self.reply({})


def command(root, *args):
    return [sys.executable, supervisor, "--root", root, "--binary", binary, *args]


def prepare(root, case):
    (root / "printed.json").write_text(json.dumps({kind: CASES[case][kind][0] for kind in KINDS}))
    (root / "calls.txt").write_text("")


def check(root, case, readiness):
    rows = readiness["runtimes"]
    for kind in KINDS:
        assert rows[kind]["installed"], (case, kind)
        actual, expected = rows[kind]["version"], CASES[case][kind][1]
        assert actual == expected, (case, kind, actual, expected)
    assert MARK not in json.dumps(readiness), case
    # An unreadable version hides no Claude model. A readable one hides those
    # that need a newer release.
    models = rows["claude"]["models"]
    assert ("claude-opus-5-6" in models) == (case in ("raw", "raw-foreign", "foreign")), (case, models)
    assert ("claude-haiku-5-5" in models) == (case != "old"), (case, models)
    assert sorted((root / "calls.txt").read_text().splitlines()) == list(KINDS), case


def doctor(root, server, case):
    prepare(root, case)
    with server.serving("versions " + case):
        result = subprocess.run(command(root, "doctor"), text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, (case, result.returncode)
    readiness = json.loads(result.stdout)["readiness"]
    check(root, case, readiness)
    for key, minimum in (("antigravity", "1.5.15"), ("claude-code", "2.1.74")):
        older = readiness["harnesses"][key]["detail"].endswith("older than the supported minimum " + minimum)
        assert older == (case == "old"), (case, key)


def managed(root, server, case):
    prepare(root, case)
    server.reports = []
    with server.run(command(root, "run"), "versions managed " + case) as child:
        until = time.monotonic() + 20
        while child.poll() is None and time.monotonic() < until:
            rows = server.reports[-1]["runtimes"] if server.reports else {}
            if rows and all(rows[kind].get("version") == CASES[case][kind][1] for kind in KINDS):
                break
            time.sleep(.03)
        else:
            raise AssertionError((case, "versions did not reach a heartbeat"))
        check(root, case, server.reports[-1])
        assert MARK not in json.dumps(server.reports), case


with tempfile.TemporaryDirectory(prefix="runner-rattle-versions-", dir="/tmp") as directory:
    root = Path(directory)
    (root / "fake").mkdir()
    (root / "fake/tool.py").write_text(TOOL)
    with Fixture(("127.0.0.1", 0), Hub) as server:
        (root / "runner.json").write_text(json.dumps(dict(
            runner_id="sim", url=f"http://127.0.0.1:{server.server_port}", synthetic_accounts=True,
            fixture_epoch_s=1760000000, runtimes={kind: dict(probe="demo") for kind in KINDS},
            harness_versions=dict(antigravity=dict(latest="1.5.16"), claude=dict(latest="2.1.354")))))
        managed(root, server, "wrapped")
        for case in CASES:
            doctor(root, server, case)
print("Synthetic wrapped version output passed")
