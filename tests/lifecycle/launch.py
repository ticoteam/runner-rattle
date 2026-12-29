"""Record described update starts on loopback. No described command ever runs.

The pinned updater source is only parsed for its option declarations. Neither
its module nor any of its functions is imported or executed."""
import argparse
import ast
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
updater = Path(sys.argv[2]).resolve() / "runner_support/release_update.py"
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
current = "0.3.46"
project = "/fixture/projects with 'quotes' and : colons"
state_dir = project + "/state-sim"
revision = "d" * 40
owned = [project, "/fixture/other \"root\""]
UNIT = "tico-bot.service"
RUNTIME, ADDRESS = "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"
DEFAULT_BUS = {RUNTIME: "/run/user/4321", ADDRESS: "unix:path=/run/user/4321/bus"}
QUERY = ["--user", "show", "--property=KillMode", "--value", UNIT]
MISSING = "No such file or directory"


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status=200, value=None):
        payload = json.dumps({} if value is None else value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        hub = self.server
        if self.path == "/api/v2/runners/assignments":
            self.reply(value=[])
        elif self.path == f"/api/v2/runners/desired?kind={hub.kind}":
            self.reply(value=dict(version=hub.version, features=dict(runner_drain=True)))
        elif self.path == "/status":
            self.reply(value=hub.verdict)
        else:
            self.reply(404)

    def do_POST(self):
        hub = self.server
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v2/runners/heartbeat":
            hub.beats.append(message)
            # Accept the first. A refused report repeats after a second.
            self.reply(200 if len(hub.beats) == 1 else 503)
        elif self.path == "/api/v2/jobs/claim":
            self.reply(value={"attempt": None})
        elif self.path == "/update":
            self.update(message)
        else:
            self.reply(404)

    def update(self, message):
        hub = self.server
        version, launch = message["version"], message.get("launch", {})
        stage = {"systemd-run": "service", "systemctl": "mode"}.get(launch.get("program"), "detached")
        hub.calls.setdefault(version, []).append(message)
        answer = hub.answers.get(stage) if version == hub.version else None
        if answer is None:
            hub.faults.append((version, stage))
            return self.reply(500)
        if isinstance(answer, int):
            return self.reply(answer)
        if stage != "mode" and answer.get("code") == 0:
            # The generated updater ends at once, so the next release can start.
            hub.verdict = dict(state="failed", to=version, error="generated outcome")
        self.reply(value=answer)


def wait(condition, seconds=12):
    until = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < until, "synthetic launcher timed out"
        time.sleep(0.02)


@contextmanager
def runner(hub, root, env, kind="linux"):
    hub.kind, hub.version, hub.answers = kind, current, {}
    hub.verdict = dict(state="healthy", to=current)
    hub.beats, hub.calls, hub.faults, hub.number = [], {}, [], 46
    hub.status = root / "state-sim/update-status.json"
    hub.log = root / "state-sim/update.log"
    url = f"http://127.0.0.1:{hub.server_port}"
    launcher = dict(root=project, python="/fixture/python", started=revision, owned_roots=owned, uid=4321, env=env)
    config = dict(url=url, runner_id="sim", projects_dir="bots", kind="docker" if kind == "docker" else "checkout",
                  release=current, synthetic_updates=True, updater_url=url, update_poll_ms=100,
                  update_launcher=launcher)
    (root / "runner.json").write_text(json.dumps(config))
    (root / "bots").mkdir()
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        wait(lambda: hub.beats)
        yield
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert child.returncode == 0
    assert not hub.faults, hub.faults


def offer(hub, **answers):
    """Offer a newer release, which also starts a fresh retry history."""
    hub.number += 1
    hub.answers = answers
    hub.version = f"0.3.{hub.number}"
    return hub.version


def launches(hub, version):
    return [message["launch"] for message in hub.calls.get(version, [])]


def succeeds(hub, count, **answers):
    version = offer(hub, **answers)
    wait(lambda: hub.verdict.get("to") == version)
    found = launches(hub, version)
    assert len(found) == count, found
    return version, found


def refused(hub, count, why, **answers):
    version = offer(hub, **answers)

    def saved():
        return json.loads(hub.status.read_text()) if hub.status.is_file() else {}

    wait(lambda: saved().get("target") == version)
    record = saved()
    assert record["cause"] == why, record
    assert record["error"] == f"update paused: {why}; retrying in 2 minutes", record
    assert (record["deferrals"], record["cause_count"], record["blocked"]) == (1, 1, False)
    assert f"Tico update: {record['error']}\n" in hub.log.read_text() or hub.log.is_symlink()
    found = launches(hub, version)
    assert len(found) == count, found
    return version, found


def declared(source):
    """Rebuild a parser from literal add_argument calls in the updater's main."""
    main = next(node for node in ast.parse(source.read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name == "main")
    parser = argparse.ArgumentParser(allow_abbrev=False, exit_on_error=False)
    names = set()
    for node in ast.walk(main):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            continue
        name = ast.literal_eval(node.args[0])
        fields = {field.arg: field.value for field in node.keywords}
        required = "required" in fields and ast.literal_eval(fields["required"])
        kind = int if isinstance(fields.get("type"), ast.Name) and fields["type"].id == "int" else str
        parser.add_argument(name, required=required, type=kind)
        names.add(name)
    assert {"--root", "--version", "--state-dir", "--pid", "--started"} <= names, names
    return parser


def updater_arguments(parser, args, version):
    assert args[:2] == ["-m", "runner_support.release_update"], args
    parsed = parser.parse_args(args[2:])
    assert (parsed.root, parsed.version, parsed.state_dir, parsed.started) == (project, version, state_dir, revision)
    assert parsed.pid > 1
    return parsed.pid


def service(parser, launch, version, variables, bus):
    """Check every argument in order and return the pid and unit name."""
    assert launch["program"] == "systemd-run"
    assert launch["env"] == dict(bus, SYSTEMD_COLORS="0", SYSTEMD_URLIFY="0")
    args = launch["args"]
    unit = args[4].removeprefix("--unit=")
    output = f"append:{state_dir}/update.log"
    prefix = ["--user", "--quiet", "--collect", "--service-type=exec", f"--unit={unit}",
              f"--working-directory={project}"]
    prefix += [f"--setenv={name}={value}" for name, value in {**variables, **bus}.items()]
    prefix += [f"--setenv=TICO_SYSTEMD_UNIT={UNIT}",
               "--setenv=TICO_GIT_OWNED_ROOTS=" + json.dumps(owned, separators=(",", ":")),
               "--setenv=TICO_UPDATE_RETRY=short", "-p", f"StandardOutput={output}",
               "-p", f"StandardError={output}", "/fixture/python"]
    assert args[:len(prefix)] == prefix, args
    pid = updater_arguments(parser, args[len(prefix):], version)
    assert re.fullmatch(rf"tico-update-{pid}-[0-9a-f]{{32}}", unit), unit
    return pid, unit


def detached(parser, launch, version, bus):
    assert launch["program"] == "/fixture/python" and launch["cwd"] == project
    assert launch["new_session"] is True and launch["output"] == state_dir + "/update.log"
    env = dict(launch["env"])
    assert json.loads(env.pop("TICO_GIT_OWNED_ROOTS")) == owned
    assert env.pop("TICO_UPDATE_RETRY") == "short" and env == bus
    return updater_arguments(parser, launch["args"], version)


def managed(hub, root, parser):
    variables = dict(PATH="/fixture/bin", HOME="/fixture/home", TICO_SUPERVISED="1")
    env = dict(variables, TICO_SYSTEMD_UNIT=UNIT, TICO_RUNNER_KIND="", FIXTURE_PRIVATE="not-forwarded")
    ok, denied = dict(code=0), dict(code=1, stderr="Failed to connect to bus: " + MISSING)
    with runner(hub, root, env):
        # Two starts from one process never share a unit name.
        seen = []
        for _ in range(2):
            version, (launch,) = succeeds(hub, 1, service=ok)
            seen.append(service(parser, launch, version, variables, DEFAULT_BUS))
        assert seen[0][0] == seen[1][0] and seen[0][1] != seen[1][1]

        # Any failure before contact may detach, but only from a control group
        # that a restart leaves alone.
        for problem in ("Failed to connect to bus: ", "Failed to set bus address: ",
                        "Failed to connect to user scope bus via local transport: "):
            failure = dict(code=1, stderr=problem + MISSING)
            error = f"systemd-run exited 1: {problem}{MISSING}"
            for mode in ("control-group", "mixed", "", "process", "none"):
                answers = dict(service=failure, mode=dict(code=0 if mode else 1, stdout=mode + "\n"))
                if mode in ("process", "none"):
                    version, found = succeeds(hub, 3, detached=ok, **answers)
                    assert detached(parser, found[2], version, DEFAULT_BUS) == seen[0][0]
                    assert f"using a detached updater (KillMode={mode})" in hub.log.read_text()
                else:
                    why = f"{error}; detached update unsafe (KillMode={mode or 'unknown'})"
                    version, found = refused(hub, 2, why, **answers)
                service(parser, found[0], version, variables, DEFAULT_BUS)
                assert found[1] == dict(program="systemctl", args=QUERY, env=DEFAULT_BUS)
                assert f"Tico update: {error}\n" in hub.log.read_text()

        # A missing program was never contacted either.
        absent = dict(failure=MISSING, missing=True)
        succeeds(hub, 3, service=absent, mode=dict(code=0, stdout="none"), detached=ok)
        refused(hub, 2, f"systemd-run: {MISSING}; detached update unsafe (KillMode=mixed)",
                service=absent, mode=dict(code=0, stdout="mixed"))
        refused(hub, 3, "detached launch denied", service=denied, mode=dict(code=0, stdout="process"),
                detached=dict(failure="detached launch denied"))

        # An uncertain start is never followed by a second one.
        refused(hub, 1, "the updater answered 503", service=503)
        refused(hub, 1, "the updater sent no launch outcome", service={})
        error = ("systemd-run exited 1: Failed to start transient service unit: "
                 "Unit tico-update-42.service already exists.")
        version, _ = refused(hub, 1, error, service=dict(
            code=1, stderr="  Failed to start transient service unit:\n Unit tico-update-42.service already exists.  \n"))
        assert f"Tico update: {error}\n" in hub.log.read_text()

        def reported():
            update = hub.beats[-1].get("update", {})
            return update.get("target") == version and error in update.get("error", "")
        wait(reported, 25)
        assert hub.beats[-1]["update"]["state"] == "idle"
        # Later polls kept the retry time and started nothing more.
        assert len(hub.calls[version]) == 1
    assert "not-forwarded" not in json.dumps(hub.calls)
    assert sorted(len(calls) for calls in hub.calls.values()) == [1] * 5 + [2] * 10 + [3] * 8


def custom_bus(hub, root, parser):
    bus = {ADDRESS: "unix:path=/custom/bus"}
    with runner(hub, root, dict(bus, TICO_SYSTEMD_UNIT=UNIT)):
        version, (launch,) = succeeds(hub, 1, service=dict(code=0))
        service(parser, launch, version, {}, bus)
    assert RUNTIME not in json.dumps(hub.calls)


def unmanaged(hub, root, parser):
    """Without a service unit there is no manager to ask, and a log is needed."""
    keep = root / "keep"
    keep.write_text("keep this content")
    (root / "state-sim").mkdir()
    (root / "state-sim/update.log").symlink_to(keep)
    with runner(hub, root, {ADDRESS: "unix:path=/custom/bus", "TICO_SYSTEMD_UNIT": "nested/tico-bot.service"}):
        refused(hub, 0, "cannot open update.log: not a private regular file")
        assert keep.read_text() == "keep this content"
        hub.log.unlink()
        version, (launch,) = succeeds(hub, 1, detached=dict(code=0))
        detached(parser, launch, version, {})
        refused(hub, 1, "launch denied", detached=dict(failure="launch denied"))
        assert hub.log.stat().st_mode & 0o777 == 0o600


def container(hub, root, parser):
    """A container start still sends only its version."""
    with runner(hub, root, dict(TICO_SYSTEMD_UNIT=UNIT), kind="docker"):
        version = offer(hub, detached=dict(code=0))
        wait(lambda: hub.verdict.get("to") == version)
    assert hub.calls == {version: [{"version": version}]}


parser = declared(updater)
with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as hub:
    server_thread = threading.Thread(target=hub.serve_forever, daemon=True)
    server_thread.start()
    try:
        for case in (managed, custom_bus, unmanaged, container):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-launch-", dir="/tmp") as tmp:
                case(hub, Path(tmp), parser)
    finally:
        hub.shutdown()
        server_thread.join(timeout=5)
print("Loopback update arguments, bus choice and launch failures passed")
