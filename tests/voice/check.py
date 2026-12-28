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
CASES = ("codex", "restart", "cancel", "closed", "missing", "lost",
         "other", "idle", "resume", "stop", "replace", "fresh", "partial", "afterpartial", "resident")
CLAUDE = r'''
import json, sys
from pathlib import Path

folder = Path(__file__).parent
resident = (folder / "case").read_text() == "resident"
if resident:
    def option(name):
        return sys.argv[sys.argv.index(name) + 1]
    assert option("--model") == "synthetic-voice-model"
    assert option("--effort") == "low"
    assert json.loads(option("--settings"))["outputStyle"] == "Concise"
    with (folder / "launches").open("a") as log:
        print("launch", file=log)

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
    if resident:
        assert text.endswith("Participant utterance:\n" + stage)
    model = "demo"
    emit(type="stream_event", event=dict(type="content_block_delta",
         delta=dict(type="thinking_delta", thinking="not spoken")))
    emit(type="stream_event", event=dict(type="content_block_delta",
         delta=dict(type="text_delta", text="Hello")))
    emit(type="stream_event", event=dict(type="content_block_stop"))
    emit(type="assistant", message=dict(model=model, content=[]))
    emit(type="result", result="Hello there",
         usage={"input_tokens": 24001 if stage == "first" and not resident else 12, "output_tokens": 1})
    stage = "next"
'''

CODEX = r'''
import json, sys, time
from pathlib import Path

def emit(**kwargs):
    print(json.dumps(kwargs), flush=True)

folder = Path(__file__).parent
case = (folder / "case").read_text()
thread = "call-" + ("lost" if case in ("resume", "idle") else case)
turn = "0"
for line in sys.stdin:
    f = json.loads(line)
    method, params = f["method"], f["params"]
    if method == "initialize":
        emit(id=f["id"], result={})
    elif method == "thread/resume":
        assert params["excludeTurns"] is True
        assert case in ("resume", "idle", "replace")
        assert params["threadId"] == ("call-stop" if case == "replace" else "call-lost")
        if case == "replace":
            emit(id=f["id"], error=dict(message="no rollout found for thread"))
        else:
            emit(id=f["id"], result=dict(thread=dict(id=thread)))
            turn = "1"
            if case == "idle":
                while not (folder / "idle-busy").exists():
                    time.sleep(.01)
                break
    elif method == "thread/start":
        assert case not in ("resume", "idle")
        emit(id=f["id"], result=dict(thread=dict(id=thread)))
    elif method == "turn/start":
        assert (folder / (case + "-ack")).exists()
        turn = str(int(turn) + 1)
        text = params["input"][0]["text"]
        emit(id=f["id"], result=dict(turn=dict(id=turn)))
        emit(method="turn/started", params=dict(threadId=thread, turn=dict(id=turn)))
        if turn == "1":
            assert "one or two short spoken sentences" in text
            if case == "replace":
                assert text.endswith("updated primer") and "run header" not in text
            else:
                assert text.endswith("run header\n\nwarmup")
            if case == "partial":
                emit(method="turn/completed", params=dict(threadId=thread, turn=dict(id=turn, status="interrupted")))
                continue
            spoken, answer = "warm secret", "warm secret"
        else:
            assert text.endswith("Participant utterance:\nfirst") or text.endswith("Participant utterance:\nnext") or text.endswith("hold")
            assert ("Updated call notes" in text) == (turn == "2" and case != "replace")
            if text.endswith("hold"):
                continue
            spoken, answer = "Hello", "Hello there"
        def usage(n):
            # The provider total includes cached input. The hub splits it.
            return dict(inputTokens=100*n, cachedInputTokens=25*n, outputTokens=4*n, totalTokens=104*n)
        emit(method="thread/tokenUsage/updated", params=dict(threadId=thread, turnId=turn,
             tokenUsage=dict(total=usage(int(turn)), last=usage(1))))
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
        if case == "idle":
            (hub.fake / "idle-busy").touch()
        elif case == "closed":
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
            if hub.pause.is_set() or hub.index == len(CASES) or hub.index != len(hub.done):
                self.reply({})
                return
            case = CASES[hub.index]
            hub.index += 1
            runtime = "claude" if case in ("restart", "missing", "resident") else "codex"
            config = dict(runtime=runtime)
            if case == "resident":
                config.update(model="synthetic-voice-model", reasoning_effort="low", output_style="Concise")
            (hub.fake / "case").write_text(case)
            meeting = dict(voice_call="synthetic", notes_stamp=hashlib.sha256(b"agenda").hexdigest()
                           if case == "resume" else "")
            self.reply(dict(attempt=dict(id=case, bot="voice", job_id="other" if case == "other" else "same",
                       config=config,
                       lease_seconds=90, run_header="run header", message=dict(sender_id="keeper",
                       body="primer\n\nwarmup", refs=dict(live_meeting=meeting)))))
        elif path == "runners/heartbeat":
            self.reply(dict(turns_at_once=1, voice_inputs_v1=True))
        elif path.startswith("attempts/"):
            case, route = path.split("/")[1:3]
            if route == "started":
                if case in hub.starts:
                    hub.errors.append("duplicate start")
                hub.starts[case] = body
                (hub.fake / (case + "-ack")).touch()
                self.reply({})
            elif route.startswith("inputs?voice="):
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
                if case == "lost" and case not in hub.done:
                    hub.pause.set()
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
    hub.fake, hub.starts, hub.pause = fake, {}, Event()
    (fake / "codex.py").write_text(CODEX)
    (fake / "claude.py").write_text(CLAUDE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="voice", capacity=1,
               projects_dir="projects", token="synthetic", synthetic_renew_ms=600)
    (root / "runner.json").write_text(json.dumps(cfg))
    def launch():
        return subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root,
                                 "--binary", binary, "run"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    child = launch()
    try:
        check(hub.pause.wait(45), f"voice restart blocked after {len(hub.done)} jobs")
        child.terminate()
        check(child.wait(timeout=10) == 0, "first controller shutdown")
        hub.pause.clear()
        child = launch()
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
        check(phases[0] == ("restart" if case == "replace" else "busy"), case + " start")
        if case not in ("restart", "missing", "resident"):
            thread = "call-" + ("lost" if case in ("resume", "idle") else case)
            check(hub.starts[case].get("thread_id") == thread and
                  hub.starts[case].get("harness_allocated") is True, case + " prepared identity")
        expected = "failed" if case in ("missing", "partial") else "interrupted" if case in ("lost", "stop", "idle") else "completed"
        check(result["outcome"] == expected, case + " result")
        if case == "idle":
            check(result.get("yielded") is True, "idle app server exit returns the call")
        if case in ("resume", "codex"):
            count = 2 if case == "resume" else 3
            usage = result["usage"]
            check((usage["input_tokens"], usage["cached_tokens"], usage["output_tokens"]) ==
                  (75 * count, 25 * count, 4 * count), (case, "session metering", usage))
        rows = list(hub.events.get(case, {}).values())
        check(len(rows) == result["last_seq"], case + " sequence")
        check(all(row["kind"] in ("delta", "message") for row in rows), case + " unexpected event")
        check(all(row["payload"]["text"] in (" ", "Hello", "Hello there") for row in rows),
              case + " muted, thought or primer text")
        if case in ("restart", "missing"):
            check("restart" in phases, "context refresh")
        if case == "resident":
            check("restart" not in phases and (fake / "launches").read_text().splitlines() == ["launch"],
                  "Claude resident voice process")
        if case in ("stop", "lost"):
            check(case in hub.stopped, case + " renewal")
        final = [row["payload"] for row in rows if row["kind"] == "message"]
        ids = ["question-1", "question-2"] if case in ("resident", "restart", "codex", "other", "resume", "replace", "fresh", "afterpartial") else (
            ["question-2"] if case == "cancel" else ["question-1"] if case == "missing" else [])
        check([v["voice_turn"] for v in final] == ids, case + " question sequence")
        for row in final:
            check(row["text"] == "Hello there" and row["final"], "voice final")
            timing = row["timing"]
            check(timing["poll_ms"] >= 0 and timing["first_text_ms"] >= timing["first_frame_ms"], "voice clock")
            if case in ("restart", "resident"):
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
