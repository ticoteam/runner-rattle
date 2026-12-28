"""Exercise isolated voice sessions over supervisor pipes and loopback HTTP."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Event

ROOT = Path(__file__).resolve().parents[2]
CASES = ("codex", "restart", "cancel", "closed", "missing", "lost", "stop")
CLAUDE = r'''
import json, sys

def emit(**kwargs):
    print(json.dumps(kwargs), flush=True)

stage = ""
for line in sys.stdin:
    frame = json.loads(line)
    text = frame["message"]["content"][0]["text"]
    if not stage:
        if "updated primer" in text:
            assert "run header" not in text
            stage = "next"
        else:
            assert text.endswith("run header\n\nwarmup")
            stage = "first"
        emit(type="system", subtype="init", session_id="voice")
        emit(type="result", result="warm secret", usage={"input_tokens": 1, "output_tokens": 1})
        continue
    assert "Participant utterance:" in text
    assert ("Updated call notes" in text) == (stage == "first")
    model = "demo"
    emit(type="stream_event", event=dict(type="content_block_delta",
         delta=dict(type="thinking_delta", thinking="not spoken")))
    emit(type="stream_event", event=dict(type="content_block_delta",
         delta=dict(type="text_delta", text="Hello")))
    emit(type="stream_event", event=dict(type="content_block_stop"))
    emit(type="assistant", message=dict(model=model, content=[]))
    emit(type="result", result="Hello there",
         usage={"input_tokens": 24001 if stage == "first" else 12, "output_tokens": 1})
'''

CODEX = r'''
import json, sys

def emit(**kwargs):
    print(json.dumps(kwargs), flush=True)

thread = "call-thread"
turn = "0"
for line in sys.stdin:
    f = json.loads(line)
    method, params = f["method"], f["params"]
    if method == "initialize":
        emit(id=f["id"], result={})
    elif method == "thread/start":
        emit(id=f["id"], result=dict(thread=dict(id=thread)))
    elif method == "turn/start":
        turn = str(int(turn) + 1)
        text = params["input"][0]["text"]
        emit(id=f["id"], result=dict(turn=dict(id=turn)))
        emit(method="turn/started", params=dict(threadId=thread, turn=dict(id=turn)))
        if turn == "1":
            assert "one or two short spoken sentences" in text and text.endswith("run header\n\nwarmup")
            spoken, answer = "warm secret", "warm secret"
        else:
            assert text.endswith("Participant utterance:\nfirst") or text.endswith("Participant utterance:\nnext") or text.endswith("hold")
            assert ("Updated call notes" in text) == (turn == "2")
            if text.endswith("hold"):
                continue
            spoken, answer = "Hello", "Hello there"
        emit(method="item/agentMessage/delta", params=dict(threadId=thread, turnId=turn, delta=spoken))
        emit(method="item/completed", params=dict(threadId=thread, turnId=turn,
             item=dict(type="agentMessage", text=answer, phase="final_answer", id="answer")))
        emit(method="turn/completed", params=dict(threadId=thread, turn=dict(id=turn, status="completed")))
    elif method == "turn/interrupt":
        assert params["turnId"] == turn
        emit(method="item/agentMessage/delta", params=dict(threadId=thread, turnId=turn, delta="muted"))
        emit(method="turn/completed", params=dict(threadId=thread, turn=dict(id=turn, status="interrupted")))
    else:
        assert method == "initialized"
'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply([])

    def inputs(self, case, phase):
        hub = self.server
        phase_list = hub.phases.setdefault(case, [])
        key = self.headers.get("Idempotency-Key", "")
        if not key.startswith("voice-input:") or key in hub.keys or case in hub.stopped:
            hub.errors.append("voice key or lease")
        hub.keys.add(key)
        phase_list.append(phase)
        state = {}
        if case == "closed":
            state["closed"] = True
        elif phase == "restart":
            if case != "missing":
                state.update(primer="updated primer", notes_stamp=hashlib.sha256(b"agenda").hexdigest())
        elif phase == "ready":
            count = phase_list.count("ready")
            if count > 2:
                state["closed"] = True
            else:
                question = "first" if count == 1 else "next"
                if count == 1 and case in ("cancel", "lost", "stop"):
                    question = "hold"
                state["turn"] = dict(id=f"question-{count}", text=question, notes="agenda")
        elif phase == "busy" and "ready" in phase_list:
            count = phase_list.count("ready")
            state["turn"] = dict(id="other" if case == "cancel" else f"question-{count}")
        self.reply(dict(call_voice=state))

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = self.path.removeprefix("/api/v2/")
        if path == "jobs/claim":
            if hub.index == len(CASES) or hub.index != len(hub.done):
                self.reply({})
                return
            case = CASES[hub.index]
            hub.index += 1
            runtime = "claude" if case in ("restart", "missing") else "codex"
            meeting = dict(voice_call="synthetic", notes_stamp="")
            self.reply(dict(attempt=dict(id=case, bot="voice", config=dict(runtime=runtime),
                       lease_seconds=90, run_header="run header", message=dict(sender_id="keeper",
                       body="primer\n\nwarmup", refs=dict(live_meeting=meeting)))))
        elif path == "runners/heartbeat":
            self.reply(dict(turns_at_once=1, voice_inputs_v1=True))
        elif path.startswith("attempts/"):
            case, route = path.split("/")[1:3]
            if route.startswith("inputs?voice="):
                self.inputs(case, route.split("=")[1])
            elif route == "inputs":
                hub.errors.append("ordinary input poll")
                self.reply({})
            elif route == "renew" and case in ("lost", "stop") and "ready" in hub.phases.get(case, []):
                hub.stopped.add(case)
                if case == "lost":
                    self.reply({"error": {"code": "stale_lease"}}, 409)
                else:
                    self.reply({"stop": True})
            elif route == "events":
                for row in body["events"]:
                    hub.events.setdefault(case, {})[row["seq"]] = row
                self.reply(dict(ack_seq=body["events"][-1]["seq"]))
            elif route == "complete":
                hub.done[case] = body
                self.reply({})
                if len(hub.done) == len(CASES):
                    hub.finished.set()
            else:
                self.reply({})
        else:
            self.reply({})


def check(value, message):
    if not value:
        raise AssertionError(message)


def run(root, binary, hub):
    fake = root / "fake"
    fake.mkdir()
    (fake / "codex.py").write_text(CODEX)
    (fake / "claude.py").write_text(CLAUDE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="voice", capacity=1,
               projects_dir="projects", token="synthetic", synthetic_renew_ms=600)
    (root / "runner.json").write_text(json.dumps(cfg))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root,
                             "--binary", binary, "run"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        check(hub.finished.wait(65), f"voice controller blocked after {len(hub.done)} jobs")
        child.terminate()
        child.wait(timeout=10)
        check(child.returncode == 0, "controller shutdown")
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    check(not hub.errors, "input isolation")
    for case in CASES:
        result = hub.done[case]
        phases = hub.phases[case]
        check(phases[0] == "busy", case + " start")
        expected = "failed" if case == "missing" else "interrupted" if case in ("lost", "stop") else "completed"
        check(result["outcome"] == expected, case + " result")
        rows = list(hub.events.get(case, {}).values())
        check(len(rows) == result["last_seq"], case + " sequence")
        check(all(row["kind"] in ("delta", "message") for row in rows), case + " unexpected event")
        check(all(row["payload"]["text"] in (" ", "Hello", "Hello there") for row in rows),
              case + " muted, thought or primer text")
        if case in ("restart", "missing"):
            check("restart" in phases, "context refresh")
        if case in ("stop", "lost"):
            check(case in hub.stopped, case + " renewal")
        final = [row["payload"] for row in rows if row["kind"] == "message"]
        ids = ["question-1", "question-2"] if case in ("restart", "codex") else (
            ["question-2"] if case == "cancel" else ["question-1"] if case == "missing" else [])
        check([v["voice_turn"] for v in final] == ids, case + " question sequence")
        for row in final:
            check(row["text"] == "Hello there" and row["final"], "voice final")
            timing = row["timing"]
            check(timing["poll_ms"] >= 0 and timing["first_text_ms"] >= timing["first_frame_ms"], "voice clock")
            if case == "restart":
                check(row["model"] == "demo", "Claude model")
        print("PASS voice", case)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.done, hub.phases, hub.events, hub.errors = {}, {}, {}, []
        hub.stopped, hub.keys, hub.index, hub.finished = set(), set(), 0, Event()
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
