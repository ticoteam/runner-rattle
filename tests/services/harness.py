"""Wake a synthetic harness action poll beside real loopback heartbeats."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
release = threading.Event()
announced = threading.Event()
stop = threading.Event()
states = []
reports = []


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value, code=200):
        raw = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
            self.wfile.flush()
            if release.wait(15):
                self.wfile.write(b'id: 2\nevent: runner\ndata: {"kind":"harness_actions"}\n\n')
                self.wfile.flush()
                announced.set()
            stop.wait(12)
        elif self.path.endswith("/runner-harness-actions"):
            if self.server.restarting:
                self.reply(dict(actions=self.server.actions))
                return
            action = "unpin" if release.is_set() else "pin"
            request = dict(id=action, action=action, harness="claude-code", synthetic=True)
            self.reply(dict(actions=[request, request]))
        elif self.path.endswith("/runners/assignments"):
            self.reply([])
        else:
            self.reply({})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            row = body["readiness"].get("harnesses", {}).get("claude-code", {})
            if row:
                states.append((row["pinned"], row["pin"], row["version"]))
                self.server.rows.append(row)
            self.reply(dict(relay_hints_v1=True))
        elif "/runner-harness-actions/" in self.path:
            reports.append((self.path.split("/")[-2], body["state"]))
            self.reply({}, 503 if self.server.refuse else 200)
        else:
            self.reply({})


def exercise(root, hub):
    hub.restarting = False
    hub.refuse = False
    hub.rows = []
    policy = dict(managed=True, latest="2.1.321")
    cfg = dict(runner_id="sim", url=f"http://127.0.0.1:{hub.server_port}",
               synthetic_events=True, synthetic_harness=True,
               harness_versions=dict(claude=policy),
               runtimes=dict(claude=dict(version="2.1.321", installed=True, authenticated="ready")))
    (root / "runner.json").write_text(json.dumps(cfg))
    proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)

    def wait(predicate, timeout):
        end = time.monotonic() + timeout
        while not predicate():
            assert proc.poll() is None and time.monotonic() < end, "missing fixture harness acknowledgment"
            time.sleep(.02)

    try:
        wait(lambda: reports and states and states[-1] == (True, "2.1.321", "2.1.321"), 12)
        assert reports == [("pin", "done")]
        release.set()
        assert announced.wait(2)
        wait(lambda: len(reports) >= 2 and states[-1] == (False, "", "2.1.321"), 4)
        assert reports == [("pin", "done"), ("unpin", "done")]
    finally:
        stop.set()
        proc.terminate()
        proc.wait(timeout=10)
    assert proc.returncode == 0


def restarts(root, hub):
    hub.restarting = True
    path = root / "state-sim" / "_harness_labels.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text())["claude"]["pin"] == ""
    config = json.loads((root / "runner.json").read_text())
    config.update(synthetic_events=False, fixture_epoch_s=1700000000)

    def check(predicate, requests=()):
        hub.rows, hub.actions = [], requests
        (root / "runner.json").write_text(json.dumps(config))
        proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        try:
            end = time.monotonic() + 12
            while not hub.rows or not predicate(hub.rows[-1]):
                assert proc.poll() is None and time.monotonic() < end, "missing restored harness label"
                time.sleep(.02)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
        assert proc.returncode == 0

    request = dict(id="pin-again", action="pin", harness="claude-code", synthetic=True)
    hub.refuse = True
    check(lambda row: row["pinned"] and ("pin-again", "done") in reports, [request])
    stored = json.loads(path.read_text())
    assert stored["claude"]["pin"] == "2.1.321"
    config["harness_versions"]["claude"]["latest"] = "2.1.400"
    # The request ID is process-local. The hub offers the same pin again
    # when the prior process stopped before the hub accepted the report.
    hub.refuse = False
    before = len(reports)
    check(lambda row: row["pin"] == "2.1.321" and row["version"] == "2.1.321" and
          len(reports) > before, [request])
    assert hub.rows[0]["pinned"]
    assert reports[before:] == [("pin-again", "done")]
    # An old activity timestamp alone cannot prove idle after a stop
    # interrupted a turn. Resume the cold wait from process startup.
    stored["claude"].update(pin="", busy=True, warm=1699990000000, target="2.1.400", since=1699990000000)
    path.write_text(json.dumps(stored))
    check(lambda row: row["state"] == "updating" and row["version"] == "2.1.321"
          and not json.loads(path.read_text())["claude"]["busy"])
    config.update(fixture_epoch_s=1700003610)
    check(lambda row: row["state"] == "idle" and row["version"] == "2.1.400")
    assert "target" not in json.loads(path.read_text())["claude"]
    moved = root / "other.json"
    path.rename(moved)
    path.symlink_to(moved)
    before = moved.read_bytes()
    check(lambda row: row["state"] == "failed" and row["version"] == "2.1.321")
    assert path.is_symlink() and moved.read_bytes() == before


def retry_schedule(root):
    policy = dict(managed=False, latest="2.1.321", fixture_probes=[False] * 7 + [True])
    config = dict(runner_id="sim", synthetic_harness=True, harness_versions=dict(claude=policy),
                  runtimes=dict(claude=dict(installed=True, version="2.1.300", authenticated="ready")))
    events = []
    due = 0
    for seconds in [60, 120, 240, 480, 960, 1800, 1800]:
        events += [dict(op="tick", at_ms=due), dict(op="readiness", at_ms=due)]
        due += seconds * 1000
        events += [dict(op="tick", at_ms=due - 1), dict(op="readiness", at_ms=due - 1)]
    events += [dict(op="tick", at_ms=due), dict(op="readiness", at_ms=due)]

    def replay(assignments):
        request = dict(config=config, events=events, assignments=assignments)
        proc = subprocess.run([binary, "--services"], cwd=root, env=dict(TICO_SYNTHETIC="1"),
                              input=json.dumps(request) + "\n", text=True,
                              capture_output=True, timeout=10, check=True)
        return [r["actions"][0]["harnesses"]["claude-code"] for r in json.loads(proc.stdout)["states"][1::2]]

    assert all(r["state"] == "idle" and r["source"] == "path" for r in replay([]))
    rows = replay([dict(bot="demo", state="active", config=dict(runtime="claude"))])
    assert all(r["state"] == "failed" and r["version"] == "2.1.300" and r["source"] == "path"
               for r in rows[:-1])
    assert rows[-1]["version"] == "2.1.321" and rows[-1]["source"] == "tools"


with tempfile.TemporaryDirectory(prefix="runner-rattle-harness-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(tmp), server)
            restarts(Path(tmp), server)
            retry_schedule(Path(tmp))
        finally:
            server.shutdown()
            thread.join(timeout=5)
print("Loopback event woke the owner action poll and changed only fixture labels")
