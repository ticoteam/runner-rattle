"""Real loopback sockets, isolated process groups, and disposable state only."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time

BINARY = Path(sys.argv[1]).resolve()
SUPERVISOR = Path(__file__).resolve().parents[1] / "supervisor.py"
FAKE = """
import json, sys, time
def emit(**kw):
    print(json.dumps(kw), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    if request["type"] == "abort":
        emit(type="agent_settled", aborted=True)
    if request["type"] != "prompt":
        continue
    prompt = request["message"]
    emit(type="session", id="synthetic-session")
    emit(type="message_update", assistantMessageEvent={"type":"text_delta", "delta":"a"})
    if prompt == "stop":
        continue
    if prompt == "hold":
        time.sleep(0.4)
    emit(type="message_end", message={"role":"assistant","content":"answer", "usage":{"input":10,"output":2}})
    emit(type="agent_settled")
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.respond(*self.server.handle_request_data(self.path, None, ""))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.respond(*self.server.handle_request_data(self.path, body, self.headers.get("Idempotency-Key")))

    def respond(self, status, data):
        if not status:
            self.close_connection = True
            return
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Hub(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.claims = []
        self.completed = {}
        self.keys = {}
        self.events = {}
        self.starts = []
        self.adopts = []
        self.renewed = []
        self.lost = False
        self.failed = False
        self.lock = threading.Lock()
        self.done = threading.Event()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_request_data(self, path, data, key):
        with self.lock:
            assert path.startswith("/api/v2/")
            path = path[8:]
            if path == "runners/enroll":
                assert data["code"] == "synthetic" and data["platform"] == "linux"
                return 200, dict(runner_id="test", token="synthetic", capacity=3, unknown=True)
            if path == "runners/eligible":
                return 200, [dict(bot="qa", generation=2), dict(bot="here", runner_id="test")]
            if path == "runners/adopt":
                self.adopts.append(data)
                return 200, {}
            if path in ("runners/assignments", "runners/me/repositories"):
                return 200, []
            if path == "runners/heartbeat":
                assert data["capacity"] == 3 and data["platform"] == "linux"
                return 200, dict(turns_at_once=3)
            if path == "jobs/claim":
                self.claims.append((key, data))
                if len(self.claims) == 1:
                    return 0, {}
                if key not in self.keys:
                    self.keys[key] = len(self.keys)
                i = self.keys[key]
                if i >= 3:
                    return 200, {}
                return 200, {"attempt": dict(
                    id=f"a{i}", bot=f"bot{i}", prompt=["hold", "quick", "stop"][i],
                    config=dict(runtime="pi"), lease_seconds=60)}
            _, aid, action = path.split("/", 2)
            if action == "started":
                assert key == f"started:{aid}"
                self.starts.append(aid)
                return 200, {}
            if action == "inputs":
                return 200, {"messages": []}
            if action == "renew":
                self.renewed.append(aid)
                return 200, dict(stop=True, lease_seconds=60, stop_reason="synthetic stop")
            if action == "events":
                batch = data["events"]
                assert key == f"events:{aid}:{batch[0]['seq']}:{batch[-1]['seq']}"
                rows = self.events.setdefault(aid, {})
                for row in batch:
                    assert rows.setdefault(row["seq"], row) == row
                if aid == "a0" and not self.lost:
                    self.lost = True
                    return 0, {}
                if aid == "a1" and not self.failed:
                    self.failed = True
                    return 503, {}
                return 200, {"ack_seq": batch[-1]["seq"]}
            if action == "complete":
                assert key == f"complete:{aid}"
                assert list(self.events[aid]) == list(range(1, data["last_seq"] + 1))
                self.completed[aid] = data
                if len(self.completed) == 3:
                    self.done.set()
                return 200, {}
            return 404, {}


def test(root, hub):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(FAKE)
    (root / "fixture.json").write_text('{"code":"synthetic"}')
    cmd = [sys.executable, str(SUPERVISOR), "--root", str(root), "--binary", str(BINARY)]

    def call(*args, ok=True):
        answer = subprocess.run([*cmd, *args], text=True, capture_output=True, timeout=15)
        assert (answer.returncode == 0) == ok, (args[0], answer.returncode)
        if ok:
            if args[0] == "adopt":
                return answer.stdout.splitlines()
            return json.loads(answer.stdout)

    setup = ["enroll", "--url", hub.origin, "--code-file", "fixture.json",
             "--label", "fixture", "--projects", "projects"]
    assert call(*setup)["runner_id"] == "test"
    call(*setup, ok=False)
    assert call("status")["assignments"] == []
    call("adopt", ok=False)
    assert call("adopt", "--bot", "qa", "--bot", "here") == ["Assigned qa to this machine"]
    assert hub.adopts == [{"bot": "qa", "expected_generation": 2}]
    assert call("doctor")["checks"] == []
    assert call("profile", "add", "first")["default_profile"] == "first"
    assert call("profile", "add", "second")["default_profile"] == "first"
    assert len(call("profile", "list")["profiles"]) == 2
    call("profile", "login", "second", "pi", ok=False)
    assert call("screen", "on")["screen"] == "on"
    assert call("screen", "status")["screen"] == "on"
    assert call("screen", "off")["screen"] == "off"
    private = root / "runner.json"
    assert private.stat().st_mode & 0o777 == 0o600
    assert json.loads(private.read_text())["unknown"]
    print("Synthetic CLI registration, status, doctor, adoption, profiles, screen and private writes passed", flush=True)
    run = subprocess.Popen([*cmd, "run"], text=True, stdout=subprocess.PIPE)
    try:
        for _ in range(300):
            if hub.starts or run.poll() is not None:
                break
            time.sleep(0.02)
        assert hub.starts, "no started attempt"
        call("run", ok=False)
        assert hub.done.wait(30), (len(hub.claims), len(hub.starts), len(hub.completed), len(hub.renewed))
        run.send_signal(signal.SIGTERM)
        output, _ = run.communicate(timeout=10)
        assert run.returncode == 0 and json.loads(output)["finished"] == 3
    finally:
        if run.poll() is None:
            run.terminate()
            try:
                run.wait(timeout=5)
            except subprocess.TimeoutExpired:
                run.kill()
                run.wait()
    assert hub.claims[0] == hub.claims[1]
    assert sorted(hub.starts) == ["a0", "a1", "a2"]
    assert "bot0|main" in hub.claims[2][1]["busy_lanes"]
    assert hub.failed and hub.lost
    assert hub.renewed == ["a2"]
    assert hub.completed["a2"]["outcome"] == "interrupted"
    for aid in ("a0", "a1"):
        row = hub.completed[aid]
        assert row["outcome"] == "completed" and row["text"] == "answer"
        assert "thread_id" not in row and "error" not in row
        records = (root / f"state-test/{aid}.outbox").read_text().splitlines()
        receipt, = [v["data"] for v in map(json.loads, records) if v["op"] == "completion"]
        assert receipt["thread_id"] == "synthetic-session"
        assert any(e["kind"] == "delta" for e in hub.events[aid].values())
    print("Three concurrent Pi turns, lock exclusion, lost claim, failed uploads, renew/stop and shutdown passed")


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, Hub() as server:
    try:
        test(Path(tmp), server)
    finally:
        server.shutdown()
