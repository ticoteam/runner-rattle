"""Synthetic loopback relay handoff. Emit only case names and fixed assertions."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Event

from threads import ROOT, Handler
from wire import validate_completion

CHILD = r'''
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit
import json, os, sys, time

root = Path(os.environ["HOME"])
with (root / "starts").open("a") as log:
    print("started", file=log)
agent = root / os.environ["TICO_FIXTURE_PI_DIR"]
gate = agent / "relay.json"
provider = json.loads((agent / "models.json").read_text())["providers"]["tico"]
endpoint = urlsplit(provider["baseUrl"])
assert endpoint.hostname == "127.0.0.1" and endpoint.path == "/gateway"
assert not any("synthetic-fixture" in value for value in os.environ.values())

def emit(**frame):
    print(json.dumps(frame), flush=True)

def call(label, expected, path="/gateway/chat/completions", method="POST", body="{}"):
    conn = HTTPConnection("127.0.0.1", endpoint.port, timeout=5)
    try:
        conn.request(method, path, body, {"Authorization": "Bearer " + label,
                                          "X-Tico-Bot": "forged", "User-Agent": "fake-child"})
        reply = conn.getresponse()
        assert reply.status == expected and not reply.getheader("Location")
        raw = reply.read()
        assert raw == (b'{"fixture":true}' if expected == 200 else b"")
    finally:
        conn.close()

def unavailable(label):
    while gate.exists():
        time.sleep(.01)
    call(label, 503)

previous = None
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] == "clear_queue":
        unavailable(previous)
        (root / "refused-stop").touch()
        emit(type="response", id=req["id"], command="clear_queue", success=True, data=dict(steering=[]))
        continue
    if req["type"] == "abort":
        emit(type="agent_settled", aborted=True)
        continue
    assert req["type"] == "prompt"
    case = req["message"]
    assert gate.stat().st_mode & 0o777 == 0o600
    label = json.loads(gate.read_text())["label"]
    assert label and label != previous
    emit(type="session", id="fixture-thread")
    if previous:
        call(previous, 401)
    previous = label
    if case == "first":
        call("wrong", 401)
        call(label, 404, path="/gateway/decisions")
        call(label, 404, path="/gateway/chat/completions?other")
        call(label, 405, method="GET")
        call(label, 400, body="[]")
        call(label, 502)
    call(label, 200)
    if case in ("loss", "stop"):
        emit(type="message_update", assistantMessageEvent=dict(type="text_delta", delta="answer"))
        (root / ("renew-" + case)).touch()
        if case == "stop":
            continue
        unavailable(label)
        (root / "refused-loss").touch()
    emit(type="message_end", message=dict(role="assistant", content="answer"))
    emit(type="agent_settled")
    if case in ("first", "second"):
        unavailable(label)
        (root / ("parked-" + case)).touch()
'''


class Gateway(Handler):
    def do_POST(self):
        hub = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.path == "/v1/gateway/chat/completions":
            hub.calls.append(raw == b"{}" and
                             self.headers.get_all("Authorization") == ["Bearer synthetic-fixture"] and
                             self.headers.get_all("X-Tico-Bot") == ["synthetic-bot"] and
                             self.headers.get_all("User-Agent") == ["Tico-Client/0.2.1"])
            if hub.cases[0] == "first" and len(hub.calls) == 1:
                self.send_response(307)
                self.send_header("Location", f"http://127.0.0.1:{hub.server_port}/ignored")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self.reply(dict(fixture=True, discarded="fixture response metadata"))
        if self.path == "/ignored":
            hub.calls.append(False)
            return self.reply({})
        data = json.loads(raw or b"{}")
        aid, action = self.path.split("/")[-2:]
        if action == "claim" and hub.index == len(hub.done) and hub.index < len(hub.cases):
            if hub.index and not (hub.root / ("parked-" + hub.cases[hub.index - 1])).exists():
                return self.reply({})
            case = hub.cases[hub.index]
            hub.index += 1
            config = dict(runtime="pi", model="tico-medium-1.1", synthetic_pi_agent=True,
                          synthetic_pi_relay=True, synthetic_gateway_url="https://unused.invalid")
            return self.reply(dict(attempt=dict(id=case, bot="fixture", thread_id="fixture-thread",
                               prompt=case, config=config, lease_seconds=90, integrations=dict(gateway=True))))
        if action == "renew" and (hub.root / ("renew-" + aid)).exists():
            if aid == "stop":
                return self.reply(dict(stop=True, lease_seconds=90))
            return self.reply({}, 403)
        if action == "events":
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if action == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if action == "complete":
            hub.done[aid] = data
            self.reply({})
            if len(hub.done) == len(hub.cases):
                hub.end.set()
            return
        self.reply({})


def run(binary, cases):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(CHILD)
        hub.root, hub.cases, hub.index, hub.calls, hub.done, hub.end = root, cases, 0, [], {}, Event()
        Thread(target=hub.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{hub.server_port}"
        integrations = dict(gateway=url + "/v1/gateway", isolated=cases != ("denied",))
        cfg = dict(url=url, runner_id="gateway", token="synthetic", keep_warm=True, capacity=1,
                   projects_dir="projects", synthetic_pi_relay=True, synthetic_renew_ms=90,
                   synthetic_integrations=integrations)
        (root / "runner.json").write_text(json.dumps(cfg))
        child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(25), f"gateway stalled at claim {hub.index}, calls {len(hub.calls)}"
            child.terminate()
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            hub.shutdown()
        for case in cases:
            row = hub.done[case]
            validate_completion(row)
            status = {"stop": "interrupted", "denied": "failed"}.get(case, "completed")
            assert row["outcome"] == status, "gateway outcome " + case
            if status == "completed":
                assert row["text"] == "answer"
            if case in ("stop", "loss"):
                assert (root / ("refused-" + case)).exists()
        if cases == ("denied",):
            assert not hub.calls and not (root / "starts").exists()
        else:
            assert (root / "starts").read_text().splitlines() == ["started"]
            assert hub.calls == [True] * (len(cases) + int(cases[0] == "first"))
        assert not list((root / "state-gateway").glob("pi-agent-*"))
        print("PASS disposable loopback gateway", *cases)


if __name__ == "__main__":
    for group in (("first", "second", "loss"), ("stop",), ("denied",)):
        run(str(Path(sys.argv[1]).resolve()), group)
