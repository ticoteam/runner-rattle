"""Synthetic checks use one fixed tool child and a loopback heartbeat."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
epoch = 1_704_067_200


def schedule(root):
    def reply(i, code):
        frame = json.dumps(dict(synthetic=True, code=code, reason="private-detail"))
        return [dict(op="in", id=f"svc-health-{i}", line=frame), dict(op="exit", id=f"svc-health-{i}", code=0)]

    def tick(now):
        return dict(op="tick", at_ms=now)

    read = dict(op="readiness")
    req = dict(config=dict(fixture_epoch_s=epoch, synthetic_health=dict(browser_launch=True)),
               events=[tick(0), *reply(1, 1), read, tick(20), *reply(2, 1), read, tick(299999),
                       tick(300000), *reply(3, 0), read, tick(1199999), tick(1200000), tick(1230000),
                       tick(1230001), dict(op="exit", id="svc-health-4", code=137), tick(1230002),
                       dict(op="shutdown")])
    result = subprocess.run([binary, "--services"], cwd=root, input=json.dumps(req) + "\n",
                            env=dict(TICO_SYNTHETIC="1", HOME=str(root)), text=True, timeout=10,
                            check=True, capture_output=True)
    assert "private-detail" not in result.stdout
    rows = [r["actions"] for r in json.loads(result.stdout)["states"]]
    assert "browser_launch" not in rows[3][0]
    assert not rows[7][0]["browser_launch"]["ok"] and rows[12][0]["browser_launch"]["ok"]
    assert not rows[8] and not rows[13] and not rows[16]
    assert [rows[i][0]["id"] for i in (0, 4, 9, 14, 18)] == [f"svc-health-{i}" for i in range(1, 6)]
    assert rows[15][0]["signal"] == rows[19][0]["signal"] == "KILL"


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, frame, code=200):
        data = json.dumps(frame).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply([] if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        frame = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            ready = frame["readiness"]
            self.server.reports.append(ready)
            if {"container_exec", "github_auth", "browser_launch"} <= set(ready):
                self.server.before = ready
                return self.reply(dict(error=dict(
                    detail="body.readiness.StructuredReadiness.github_auth: Extra inputs are not permitted")), 422)
            if self.server.before is not None and not self.server.done.is_set():
                self.server.after = ready
                self.reply({})
                self.server.done.set()
                return
        self.reply({})


def managed(root, hub):
    (root / "fake").mkdir()
    (root / "fake/tool.py").write_text(r'''
import json, sys
op, kind, *rest = sys.argv[1:]
assert op == "health"
with open("calls", "a") as out:
    print(kind, file=out)
result = dict(synthetic=True, reason="private-detail")
if kind == "images":
    result["listed"] = "sha256:ab python:demo\nsha256:aa busybox:demo"
elif kind == "container_exec":
    assert rest == ["sha256:aa"]
    result.update(code=125, reason="exec /bin/true: no such file or directory")
elif kind == "github_auth":
    result["code"] = 401
else:
    assert kind == "browser_launch"
    result["code"] = 0
print(json.dumps(result))
''')
    settings = dict(runner_id="fixture", fixture_epoch_s=epoch, url=f"http://127.0.0.1:{hub.server_port}",
                    synthetic_health=dict(container_exec=True, github_auth=True, browser_launch=True))
    (root / "runner.json").write_text(json.dumps(settings))
    hub.reports, hub.before, hub.done = [], None, threading.Event()
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        assert hub.done.wait(12)
        assert hub.before["container_exec"]["ok"] and hub.before["browser_launch"]["ok"]
        assert hub.before["github_auth"]["error"] == "Synthetic GitHub check returned 401"
        assert hub.after == {k: v for k, v in hub.before.items() if k != "github_auth"}
        assert "private-detail" not in json.dumps(hub.reports)
        for kind in ["container_exec", "browser_launch", "github_auth"]:
            probe = hub.before[kind]
            assert set(probe) == {"ok", "seconds", "error", "checked_at"}
            assert probe["checked_at"].startswith("2024-01-01T00:00:") and 0 <= probe["seconds"] <= 30
        counts = Counter((root / "calls").read_text().splitlines())
        assert counts == dict(container_exec=1, images=1, github_auth=2, browser_launch=1)
    finally:
        worker.terminate()
        assert worker.wait(timeout=10) == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-health-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            schedule(Path(tmp))
            managed(Path(tmp), server)
        finally:
            server.shutdown()
            th.join(timeout=5)
print("Synthetic machine checks confirmed image choice, retry, timing and field-specific rollback")
