"""Antigravity Connect with generated markers and a fake ACP session only."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"


class Fixture(ThreadingHTTPServer):
    daemon_threads = False

    def handle_error(self, request, client_address):
        # A request thread must not fail silently while the main test
        # continues on a successful report from another connection.
        self.errors.append(type(sys.exc_info()[1]).__name__)
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, row):
        data = json.dumps(row).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            hub = self.server
            routes = ("runners/heartbeat", "jobs/claim", "runner-claude-logins", "runner-logins",
                      "runner-logins/side/report", "runner-subscription-refreshes", "runners/assignments")
            route = next((name for name in routes if self.path == "/api/v2/" + name), "other")
            if (self.command == "POST" and route == "runners/heartbeat" and len(hub.beats) > 1
                    and hub.done.is_set() and hub.stopping.is_set() and hub.exited.wait(10)):
                print("Connect fixture stopped with a pending heartbeat", hub.case, flush=True)
                return
            raise AssertionError((hub.case, self.command, route, "unexpected client disconnect"))

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            return self.reply([])
        if self.path.endswith("/runner-logins"):
            return self.reply(dict(logins=[dict(id="side", synthetic=True, runtime="antigravity", kind="connect")]))
        self.reply({})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            self.server.beats.append(data["capabilities"])
            if self.server.case == "current" and len(self.server.beats) == 2:
                # Hold just this heartbeat through the terminal report
                # and observe the client closing its outstanding read.
                self.server.held.set()
                self.connection.settimeout(8)
                assert self.connection.recv(1) == b""
                assert self.server.stopping.is_set() and self.server.done.is_set()
                self.server.cancelled.set()
                return
        if self.path.endswith("/runner-logins/side/report"):
            self.server.rows.append(data)
            self.reply(dict(state=data["state"]))
            if data["state"] in ("done", "failed"):
                self.server.done.set()
            return
        self.reply({})


script = r"""
from pathlib import Path
import json, os, sys
kind, runtime, profile = sys.argv[1:]
assert runtime == "antigravity" and not profile
state = Path(__file__).resolve().parents[1] / "state-side"
assert Path.cwd().parent == state and Path.cwd().name.startswith("acp-plan-")
assert Path.home() == Path.cwd()
assert not any(k in os.environ for k in ("DISPLAY", "WAYLAND_DISPLAY", "GEMINI_API_KEY", "GEMINI_HOME"))
marker = Path("fixture-format")
assert list(Path(".").iterdir()) == [marker]
encoding = marker.read_text()
def record(action):
    with (state / "trace").open("a") as trace:
        print(action, encoding, Path.cwd().name, file=trace)
def emit(**body):
    print(json.dumps(dict(synthetic=True, **body)), flush=True)
record(kind)
if kind == "connect" and case in ("fallback", "flag", "unsupported"):
    reason = dict(fallback="unsupported_login", flag="unsupported_no_browser", unsupported="unsupported_other")[case]
    emit(verified=False, category=reason)
    sys.exit(1)
if kind in ("connect", "connect-legacy"):
    assert encoding == ("legacy" if kind == "connect-legacy" else "unified")
    if case == "choice":
        emit(phase="blocked", category="plan_selection")
    else:
        if case == "replaced":
            marker.unlink()
            marker.write_text("replacement")
        emit(verified=True, encoding="legacy" if case == "wrong" else encoding)
    sys.exit()
assert kind == "verify" and encoding == ("legacy" if case in ("fallback", "flag") else "unified")
for n, method in enumerate(("initialize", "authenticate", "session/new"), 1):
    line = json.loads(sys.stdin.readline())
    assert line["id"] == n and line["method"] == method and line["jsonrpc"] == "2.0"
    params = line["params"]
    record(method)
    if n == 1:
        assert params["clientCapabilities"] == {}
        emit(id=n, result={})
    elif n == 2:
        assert params == {"methodId":"fixture"}
        emit(id=n, result={})
    else:
        assert params == {"cwd":".", "mcpServers":[]}
        model = dict(id="model", type="select", options=[dict(value="gemini-demo")])
        if case == "refused":
            emit(id=n, error={"message":"unreported-fixture-diagnostic"})
        else:
            emit(id=n, result=dict(sessionId="test", configOptions=[] if case == "missing" else [model]))
assert not sys.stdin.read()
if case == "exit":
    sys.exit(1)
"""


def exercise(root, server, case):
    state = root / "state-side"
    state.mkdir(mode=0o700)
    (state / "operator").write_text("original")
    config = dict(url=f"http://127.0.0.1:{server.server_port}", runner_id="side", synthetic_accounts=True,
                  runtimes=dict(antigravity=dict(installed=True, authenticated="ready")))
    (root / "runner.json").write_text(json.dumps(config))
    (root / "fake").mkdir()
    (root / "fake/login.py").write_text("case = " + repr(case) + "\n" + script)
    server.case, server.beats, server.rows = case, [], []
    server.done, server.stopping, server.exited = threading.Event(), threading.Event(), threading.Event()
    server.held, server.cancelled = threading.Event(), threading.Event()
    proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)
    try:
        assert server.done.wait(12), case
        if case == "current":
            assert server.held.wait(3), "no second heartbeat"
            assert not server.cancelled.is_set()
    finally:
        server.stopping.set()
        proc.terminate()
        assert proc.wait(timeout=10) == 0
        server.exited.set()
    if case == "current":
        assert server.cancelled.wait(2), "heartbeat was not closed on stop"
        print("Connect fixture observed POST runners/heartbeat close after stop", flush=True)
    assert server.beats and all({"antigravity_acp_v1", "model_connect_v1"} <= set(b) for b in server.beats)
    assert len(server.rows) == 1
    report = server.rows[0]
    assert report["state"] == ("done" if case in ("current", "fallback", "flag") else "failed"), case
    assert (report["lines"], report["code"], report["url"]) == ([], "", "")
    assert "unreported-fixture-diagnostic" not in json.dumps(report)
    if case == "choice":
        assert report["trace"]["category"] == "plan_selection"
    trace = [line.split() for line in (state / "trace").read_text().splitlines()]
    path = ["connect"]
    if case in ("fallback", "flag"):
        path.append("connect-legacy")
        assert trace[0][2] != trace[1][2]
    if case not in ("choice", "wrong", "unsupported", "replaced"):
        path.extend(["verify", "initialize", "authenticate", "session/new"])
        assert len({t[2] for t in trace[-5:]}) == 1
    assert [t[0] for t in trace] == path, case
    assert (state / "operator").read_text() == "original"
    assert json.loads((root / "runner.json").read_text())["runtimes"] == config["runtimes"]
    left = list(state.glob("acp-plan-*"))
    if case == "replaced":
        assert len(left) == 1 and (left[0] / "fixture-format").read_text() == "replacement"
    else:
        assert not left


for scenario in ("current", "fallback", "flag", "choice", "refused", "exit", "missing", "wrong",
                 "unsupported", "replaced"):
    with Fixture(("127.0.0.1", 0), Handler) as server:
        server.errors = []
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix="runner-rattle-side-", dir="/tmp") as tmp:
                exercise(Path(tmp), server, scenario)
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert not server.errors, (scenario, server.errors)
print("Managed Antigravity Connect accepted only verified synthetic sessions with models")
