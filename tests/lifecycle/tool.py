"""One loopback tool probe in two warm turns. No arbitrary upstream bodies."""
from pathlib import Path
import json
import sys
import tempfile
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
route = "/api/v2/tool-proxy/fixture/probe"


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([] if self.path.endswith("/runners/assignments") else {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and len(hub.claims) < len(hub.names):
            if hub.claims and not (hub.root / "paused").exists():
                return self.reply({})
            name = hub.names[len(hub.claims)]
            hub.claims.append(name)
            return self.reply(dict(attempt=dict(id=name, bot="demo", thread_id="stable", lease_seconds=90,
                config=dict(runtime="pi"), integrations=dict(fixture_tool=hub.selected),
                fixture_environment=dict(TICO_FIXTURE_TOOL_PORT="1234", TICO_FIXTURE_TOOL_LABEL="spoof"),
                prompt=name)))
        if op == "fixture-relay":
            assert self.path == "/api/v2/fixture-relay" and "X-Fixture" not in self.headers
            assert "X-User-Data" not in self.headers
            assert body == dict(kind="tool", generation=1 if not hub.done else 2, method="POST", path=route)
            hub.generations.append(body["generation"])
            if len(hub.generations) == 1:
                self.send_response(307)
                self.send_header("Location", "/refused")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self.reply(dict(fixture=True, ignored="reply-only"))
        assert self.path != "/refused"
        if op == "events":
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "inputs":
            return self.reply(dict(messages=[]))
        if op == "complete":
            self.reply({})
            hub.done[aid] = body["outcome"]
            (hub.root / ("done-" + aid)).touch()
            return
        self.reply({})


CHILD = r"""
from pathlib import Path
from http.client import HTTPConnection
import json, os, sys, time

root = Path.home()
with (root / "starts").open("a") as starts:
    print("started", file=starts)
label = os.environ.get("TICO_FIXTURE_TOOL_LABEL")
port = os.environ.get("TICO_FIXTURE_TOOL_PORT")

def probe(expected, tag=label, path=route, body="{}", method="POST"):
    conn = HTTPConnection("127.0.0.1", int(port), timeout=5)
    try:
        conn.request(method, path, body, {"X-Fixture": tag, "X-User-Data":"discard"})
        result = conn.getresponse()
        assert result.status == expected and not result.getheader("Location")
        assert result.read() == (b'{"fixture":true}' if expected == 200 else b"")
    finally:
        conn.close()

for line in sys.stdin:
    msg = json.loads(line)
    if msg["type"] != "prompt":
        continue
    case = msg["message"]
    if case == "unused":
        assert not label and not port
    else:
        assert label and port and label != "spoof" and port != "1234"
        if case == "first":
            probe(401, tag="wrong")
            probe(404, path=route + "/extra")
            probe(404, path=route + "?q=1")
            probe(405, method="GET")
            probe(400, body="[]")
            probe(502)
        probe(200)
    print(json.dumps(dict(type="session", id="stable")))
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="observed"))))
    print(json.dumps(dict(type="agent_settled")), flush=True)
    if case in ("first", "again"):
        while not (root / ("done-" + case)).exists():
            time.sleep(.01)
        probe(401)
        (root / ("paused" if case == "first" else "retired")).touch()
"""


def exercise(root, hub, enabled, isolated, selected):
    hub.root, hub.claims, hub.generations, hub.done = root, [], [], {}
    active = enabled and isolated and selected
    hub.selected = selected
    hub.names = ["first", "again"] if active else ["denied" if selected else "unused"]
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text("route = " + repr(route) + "\n" + CHILD)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="tool", projects_dir="projects",
               synthetic_tool_relay=enabled, synthetic_integrations=dict(isolated=isolated),
               keep_warm=True, capacity=1)
    (root / "runner.json").write_text(json.dumps(cfg))
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    with hub.run(args, "warm-tool") as worker:
        deadline = time.monotonic() + 15
        while len(hub.done) < len(hub.names) or (active and not (root / "retired").exists()):
            assert worker.poll() is None and time.monotonic() < deadline, (hub.done, hub.generations)
            time.sleep(.02)
    assert hub.done == {name: "failed" if name == "denied" else "completed" for name in hub.names}
    assert hub.generations == ([1, 1, 2] if active else [])
    if active or not selected:
        assert (root / "starts").read_text().splitlines() == ["started"]
    else:
        assert not (root / "starts").exists()


for settings in [(True, True, True), (False, True, True), (True, False, True), (True, True, False)]:
    with tempfile.TemporaryDirectory(prefix="runner-rattle-tool-", dir="/tmp") as tmp:
        with Fixture(("127.0.0.1", 0), Hub) as server:
            exercise(Path(tmp), server, *settings)
print("Warm synthetic tool probe rotated grants and rejected paused or unconfigured calls")
