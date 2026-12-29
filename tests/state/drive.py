"""Observe streamed progress, reply selection and timings through the loopback driver."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from restart import Endpoint

CHILD = """
import json, sys
def emit(**fields):
    print(json.dumps(fields), flush=True)

request = json.loads(sys.stdin.readline())
if request["type"] == "prompt":
    if request["message"] == "blank":
        emit(type="message_update", assistantMessageEvent=dict(type="text_delta", delta="   "))
    else:
        emit(type="message_end", message=dict(role="assistant", content="Before tool"))
        emit(type="tool_execution_start", toolName="fixture")
        emit(type="tool_execution_end", toolName="fixture")
    emit(type="agent_settled")
else:
    case = request["message"]["content"][0]["text"]
    def assistant(key, *parts, child=None):
        emit(type="assistant", parent_tool_use_id=child, message=dict(id=key, content=list(parts)))
    def text(value):
        return dict(type="text", text=value)
    call = dict(type="tool_use", id="call", name="Read", input={})
    if case in ("quota", "signin"):
        if case == "signin":
            emit(type="assistant", error="authentication_failed", message=dict(content=[]))
            emit(type="result", is_error=True, terminal_reason="api_error", result="Session refused")
        else:
            assistant("note", text("Checking the report"), call)
            emit(type="result", is_error=True, terminal_reason="api_error", api_error_status=429,
                 result="Selected model is at capacity (reset after 1h30m)")
        sys.exit(1)
    if case in ("progress", "failed"):
        assistant("note", text("Checking details"), call)
    else:
        assistant("first", text("Initial reply"))
        assistant("work", call, child="parent" if case == "nested" else None)
        if case == "latest":
            assistant("second", text("Another candidate"))
            assistant("third", text("Final details"))
            emit(type="user", message=dict(content=[dict(type="tool_result", tool_use_id="call", content="ok")]))
    emit(type="result", is_error=case == "failed", result="Fixture failed" if case == "failed" else "")
"""

CASES = dict(blank="", tool="", progress="", failed="", latest="Final details", nested="Initial reply",
             signin="", quota="")


class Driver(Endpoint):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, features=dict(run_timings=True, run_timings_turn=True,
                                    run_failure=True, capacity_continue=True, limit_resets_at=True)))
        if self.path.endswith("/jobs/claim") and hub.remaining and len(hub.sent) == len(hub.finished):
            aid = hub.remaining.pop(0)
            hub.sent.add(aid)
            runtime = "pi" if aid in ("blank", "tool") else "claude"
            return self.answer(dict(attempt=dict(id=aid, bot=aid, prompt=aid,
                                                config=dict(runtime=runtime, now=1798761600), lease_seconds=90)))
        aid, op = self.path.split("/")[-2:]
        if op in ("events", "complete"):
            hub.transfers.append((self.headers.get("Idempotency-Key"), aid, op, data))
            if op == "events":
                hub.rows.setdefault(aid, []).extend(data["events"])
                return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
            hub.finished[aid] = data
            self.answer({})
            if len(hub.finished) == len(CASES):
                hub.done.set()
            return
        self.answer({})


def exercise(binary, wire_checks):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, (
            ThreadingHTTPServer(("127.0.0.1", 0), Driver)) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        for name in ("pi", "claude"):
            (root / "fake" / (name + ".py")).write_text(CHILD)
        settings = dict(runner_id="driver", projects_dir="projects", token="synthetic",
                        url=f"http://127.0.0.1:{hub.server_port}")
        (root / "runner.json").write_text(json.dumps(settings))
        hub.remaining, hub.sent, hub.finished, hub.rows = list(CASES), set(), {}, {}
        hub.transfers, hub.done = [], threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[2] / "supervisor.py",
            "--binary", binary, "--root", root, "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(25), (proc.poll(), list(hub.finished))
            wire_checks(hub)
            for aid, expected in CASES.items():
                final = hub.finished[aid]
                assert final["outcome"] == ("failed" if aid in ("failed", "signin", "quota")
                                            else "completed"), aid
                assert final["text"] == expected, aid
                assert final["last_seq"] == len(hub.rows[aid])
                if aid == "signin":
                    assert final["failure"]["code"] == "authentication_failed"
                    assert final["failure"]["retryable"] is False
                    assert not final.get("auth_rejected") and not final.get("limited")
                    continue
                if aid == "quota":
                    assert final["limited"] and final["limit_resets_at"] == "2027-01-01T01:30:00+00:00"
                    assert final["failure"]["kind"] == "usage_limit"
                    assert final["failure"]["code"] == "api_error_429"
                    assert not final["failure"]["capacity"] and not final.get("continues")
                phases = final["timings"]["phases"]
                assert "first_output" in phases and ("first_text" in phases) == (aid != "blank"), aid
            assert any(e["kind"] == "message" and e["payload"]["text"] == "Before tool"
                       for e in hub.rows["tool"])
            for aid in ("progress", "failed"):
                assert any(e["kind"] == "message" and e["payload"]["text"] == "Checking details"
                           for e in hub.rows[aid])
            assert any(e["kind"] == "tool" and e["payload"].get("status") == "completed"
                       for e in hub.rows["latest"])
            assert any(e["kind"] == "tool" and e["payload"].get("parent_id") == "parent"
                       for e in hub.rows["nested"])
        finally:
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
    print("driver progress, tool boundaries, nested calls and first text timing passed")
