"""Synthetic request ordering. No device, proxy, login or real provider."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
plans = dict(claude=[dict(request="messages_beta", bytes=42), dict(request="count_tokens", bytes=1)],
             codex=[dict(request="responses", bytes=32 << 20), dict(request="compact", bytes=12)])
outcomes = {
    "refused": ("claude", "refused", "truncated", "refused", "failed"),
    "partial": ("claude", "truncated", "complete", "interrupted", "interrupted"),
    "earlier": ("codex", "offline", "complete", "complete", "completed"),
    "recent": ("codex", "complete", "busy", "interrupted", "interrupted"),
    "complete": ("codex", "complete", "stale", "interrupted", "completed"),
    "wrong": ("claude", "complete", "complete", "interrupted", "interrupted"),
}


def job(case):
    rt = outcomes[case][0] if case in outcomes else "codex"
    entry = dict(synthetic=True, runtime=rt, kind=rt + "_login", id="fixture",
                 delivery="model_exit", exit_generation=7)
    a = dict(id=case, bot="test-" + case, prompt=case, lease_seconds=60, subscriptions=[entry],
             config=dict(runtime=rt, primary_held="2099-01-01T00:00:00Z",
                         fallback=dict(harness="pi", model="other")),
             fixture_environment=dict(TICO_FIXTURE_CASE=case, TICO_FIXTURE_MODEL_EXIT="spoof"))
    if case == "zero":
        entry["exit_generation"] = 0
    elif case == "extra":
        entry["extra"] = "unused"
    elif case == "kind":
        entry["kind"] = "claude_login"
    elif case == "paid":
        a["attempt_credential_required"] = True
    elif case == "other":
        a["config"]["runtime"] = "pi"
    return a


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if "credential-runtime" in self.path:
            self.server.extra += 1
        self.reply([] if self.path.endswith("/assignments") else {})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            hub.offers.append(data["capabilities"])
            return self.reply(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim") and hub.queue:
            hub.case = hub.queue.pop(0)
            hub.second = threading.Event()
            return self.reply(dict(attempt=job(hub.case)))
        if self.path == "/api/v2/fixture-relay":
            case, second = hub.case, hub.second
            seq = data["sequence"]
            if seq == 1:
                assert second.wait(4)
                time.sleep(.06)
            hub.log.setdefault(case, []).append(data)
            self.reply(dict(synthetic=True, sequence=seq, generation=8 if case == "wrong" else 7,
                            result=outcomes[case][seq]))
            if seq == 2:
                second.set()
            return
        if self.path.endswith("/events"):
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/runner-claude-logins"):
            hub.extra += len(data["live"])
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = data
        self.reply({})


child = r"""
import json, os, sys
from pathlib import Path
case = os.environ["TICO_FIXTURE_CASE"]
state = os.environ["TICO_FIXTURE_MODEL_EXIT"]
assert not any(name in os.environ for name in ("TICO_FIXTURE_CLAUDE_SLOT", "TICO_FIXTURE_CODEX_SLOT"))
with (Path(__file__).parent / "seen").open("a") as trace:
    print(case, state, file=trace)
def output(**data):
    print(json.dumps(data), flush=True)
def read():
    return json.loads(sys.stdin.readline())
ok = case == "complete" or state == "complete"
if Path(__file__).stem == "claude":
    read()
    output(type="result", is_error=not ok, result="ok" if ok else "Synthetic model refused")
else:
    output(id=read()["id"], result={})
    assert read()["method"] == "initialized"
    output(id=read()["id"], result=dict(thread=dict(id=case)))
    output(id=read()["id"], result=dict(turn=dict(id="turn")))
    output(method="turn/started", params=dict(threadId=case, turn=dict(id="turn")))
    turn = dict(id="turn", status="completed")
    if not ok:
        turn.update(status="failed", error=dict(message="Usage limit", codexErrorInfo="rateLimitExceeded"))
    output(method="turn/completed", params=dict(threadId=case, turn=turn))
sys.stdin.read()
"""


def exercise(root, hub, cases, settings):
    hub.queue, hub.done, hub.log, hub.offers, hub.extra = list(cases), {}, {}, [], 0
    config = dict(runner_id="model", url=f"http://127.0.0.1:{hub.server_port}", capacity=1,
                  synthetic_accounts=True, synthetic_plans=True, synthetic_model_exits=settings)
    (root / "runner.json").write_text(json.dumps(config))
    (root / "fake").mkdir()
    for kind in plans:
        (root / "fake" / (kind + ".py")).write_text(child)
    proc = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 30
        while len(hub.done) < len(cases):
            assert proc.poll() is None and time.monotonic() < end, ("incomplete model fixtures", len(hub.done))
            time.sleep(.03)
    finally:
        proc.terminate()
        assert proc.wait(timeout=10) == 0
    assert not hub.extra and hub.offers
    assert all(not any(name.startswith("model_exit") for name in row) for row in hub.offers)
    trace = root / "fake/seen"
    expected = []
    for case in cases:
        result = hub.done[case]
        assert "fallback" not in result and "auth_rejected" not in result, case
        if case in outcomes:
            runtime, _, _, label, target = outcomes[case]
            expected.append(f"{case} {label}")
            assert hub.log[case] == [dict(kind="model_exit", runtime=runtime, operation=plans[runtime][i]["request"],
                                         generation=7, bytes=plans[runtime][i]["bytes"], sequence=i + 1)
                                     for i in (1, 0)], case
        else:
            target = "interrupted"
            assert case not in hub.log
        assert result["outcome"] == target, case
        assert bool(result.get("yielded")) == (target == "interrupted"), case
        if target == "interrupted":
            assert not result.get("limited"), case
    assert (trace.read_text().splitlines() if trace.exists() else []) == expected


with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        for cases, settings in [
            (list(outcomes) + ["zero", "kind", "paid", "extra", "other"], plans),
            (["disabled"], {}),
            (["oversize"], dict(codex=[dict(request="responses", bytes=(32 << 20) + 1)])),
            (["unsupported"], dict(codex=[dict(request="messages", bytes=1)])),
        ]:
            with tempfile.TemporaryDirectory(prefix="runner-rattle-model-", dir="/tmp") as tmp:
                exercise(Path(tmp), server, cases, settings)
    finally:
        server.shutdown()
        t.join(timeout=5)
print("Managed model metadata ordering, generation checks and transport outcomes passed")
