"""A synthetic Claude tool finishes before its in-turn inference loses its route."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from restart import Endpoint

GOAL = dict(id="g1", status="active", objective="Keep the fixture receipt", updated_at="r1")
ALLOWED = {"retry-after": "60", "x-should-retry": "true", "request-id": "req-fixture",
           "anthropic-ratelimit-unified-status": "rejected", "x-codex-primary-used-percent": "100",
           "x-codex-turn-state": "turn-state", "x-request-id": "req-secondary",
           "openai-request-id": "req-primary", "x-openai-request-id": "req-final"}
REFUSED = {"anthropic-ratelimit-requests-limit": "100", "openai-organization": "example",
           "set-cookie": "unused", "content-length": "121", "transfer-encoding": "chunked"}
CHILD = r'''
import http.client, json, os, sys
from pathlib import Path
assert json.loads(sys.stdin.readline())["type"] == "user"
assert "TICO_FIXTURE_MODEL_EXIT" not in os.environ
def emit(**row):
    print(json.dumps(row), flush=True)
emit(type="system", subtype="init", session_id="qa-session")
emit(type="assistant", message=dict(content=[dict(type="tool_use", name="Bash", id="tool1",
                                                input=dict(command="true"))]))
emit(type="user", message=dict(content=[dict(type="tool_result", tool_use_id="tool1", content="Recorded")]))
port = int(os.environ["TICO_FIXTURE_EXIT_PORT"])
label = os.environ["TICO_FIXTURE_EXIT_LABEL"]
for path, headers, status in [
        ("/v1/messages?beta=false", {}, 404),
        ("/v1/messages", {"Content-Encoding": "gzip"}, 400),
        ("/v1/messages", {"Host": "elsewhere.invalid"}, 400),
        ("/v1/messages", {"Authorization": "Bearer other"}, 401),
        ("/v1/messages", {}, 503),
        ("/v1/messages/count_tokens?beta=true", {}, 200),
        ("/v1/messages/count_tokens?beta=true", {}, 429),
        ("/v1/messages/count_tokens?beta=true", {}, 503)]:
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers.setdefault("Authorization", "Bearer " + label)
    c.request("POST", path, b"{}", headers)
    result = c.getresponse()
    assert result.status == status, (path, result.status)
    raw = result.read()
    data = json.loads(raw)
    fields = {k.lower(): v for k, v in result.getheaders()}
    assert len(fields) == len(result.getheaders()) and fields.pop("content-length") == str(len(raw))
    assert fields.pop("content-type") == "application/json" and fields.pop("connection") == "close"
    assert fields == (allowed if status == 429 else {}), fields
    if status == 503:
        assert data["error"]["code"] == "model_exit_offline"
    c.close()
(Path.home() / "observed").touch(exist_ok=False)
emit(type="result", subtype="error_during_execution", is_error=True, result="The model connection closed")
sys.stdin.read()
'''


class Exit(Endpoint):
    def do_GET(self):
        if self.path.endswith("/goal"):
            self.server.goal_reads += 1
            return self.answer(dict(goal=GOAL))
        self.answer([])

    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        op = self.path.split("/")[-1]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1))
        if op == "claim" and not hub.sent:
            hub.sent = True
            return self.answer(dict(attempt=dict(id="exit", bot="ops", prompt="synthetic", lease_seconds=90,
                config=dict(runtime="claude", harness="claude", session="bot", model="synthetic"),
                chat_goal=GOAL, conversation=dict(id="room"), message=dict(refs={}),
                subscriptions=[dict(synthetic=True, runtime="claude", kind="claude_token", id="plan",
                                    delivery="model_exit", exit_generation=3)])))
        if op == "inputs":
            return self.answer(dict(messages=[], goal=GOAL))
        if op == "started":
            hub.starts += 1
        if op == "fixture-relay":
            hub.calls.append((hub.starts, data))
            seq = data["sequence"]
            reply = dict(synthetic=True, generation=3, sequence=seq,
                         result={1: "offline", 2: "complete", 3: "refused", 4: "complete"}[seq])
            if seq >= 3:
                reply.update(provider_status=429, response_headers={**ALLOWED, **REFUSED},
                             open_frames=["ping", "pong", dict(ok=seq == 3), "payload"])
            return self.answer(reply)
        if op == "events":
            hub.events.extend(data["events"])
            return self.answer(dict(ack_seq=hub.events[-1]["seq"]))
        if op == "complete":
            hub.done.append(data)
            hub.finish.set()
        self.answer({})


with tempfile.TemporaryDirectory(prefix="runner-rattle-exit-", dir="/tmp") as tmp, \
        ThreadingHTTPServer(("127.0.0.1", 0), Exit) as hub:
    root = Path(tmp)
    hub.sent, hub.starts, hub.goal_reads = False, 0, 0
    hub.calls, hub.events, hub.done, hub.finish = [], [], [], Event()
    (root / "runner.json").write_text(json.dumps(dict(url=f"http://127.0.0.1:{hub.server_port}",
        runner_id="route", capacity=1, synthetic_accounts=True, synthetic_plans=True, synthetic_model_http=True,
        synthetic_model_exits=dict(claude=[dict(request=op, bytes=2) for op in ("messages", "count_tokens_beta")]))))
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(f"allowed = {ALLOWED!r}\n" + CHILD)
    Thread(target=hub.serve_forever, daemon=True).start()
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[2] / "supervisor.py",
        "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"], stdout=subprocess.DEVNULL)
    try:
        assert hub.finish.wait(20), (proc.poll(), hub.starts, len(hub.calls), hub.goal_reads)
        assert hub.starts == 1 and hub.goal_reads >= 1 and (root / "observed").exists(), (
            hub.starts, hub.goal_reads, hub.calls, hub.done)
        assert hub.calls == [(1, dict(kind="model_exit", runtime="claude", operation=op, bytes=2,
                                     sequence=i, generation=3))
                             for i, op in enumerate(["messages"] + ["count_tokens_beta"] * 3, 1)]
        done, = hub.done
        assert done["outcome"] == "interrupted" and done["yielded"] is True, done
        assert not any(done.get(k) for k in ("limited", "auth_rejected", "fallback"))
        assert [e["seq"] for e in hub.events] == list(range(1, done["last_seq"] + 1))
        assert [e["payload"]["status"] for e in hub.events if e["kind"] == "tool"] == ["started", "completed"]
        assert not any(e["kind"] == "goal" and e["payload"].get("status") == "stopped" for e in hub.events)
        path = root / "state-route/runner.sqlite"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            until = monotonic() + 4
            while True:
                phase, saved = db.execute("SELECT phase,completion FROM attempts WHERE id='exit'").fetchone()
                if phase == "synced":
                    break
                assert monotonic() < until
                sleep(.02)
            assert json.loads(saved)["yielded"] is True
    finally:
        if proc.poll() is None:
            proc.terminate()
        assert proc.wait(timeout=10) == 0
        hub.shutdown()
    print("Offline inference yielded once, synthetic header and open-frame checks passed")
