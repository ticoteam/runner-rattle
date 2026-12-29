"""Targeted call wakeups on a managed loopback event stream."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Event
import time
from check import CODEX, Handler, ROOT

assert __debug__


class VoiceHub(Handler):
    def do_GET(self):
        if not self.path.startswith("/api/v2/runners/me/events?"):
            return self.reply([])
        h = self.server
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(seq, event="runner", **fields):
            payload = json.dumps(dict(seq=seq, **fields))
            self.wfile.write(f"id: {seq}\nevent: {event}\ndata: {payload}\n\n".encode())
            self.wfile.flush()

        send(1, "ready", release="fixture")
        h.stream.set()
        if not h.idle.wait(10):
            return
        # The ordinary 400 ms fallback would poll during this interval.
        send(2, kind="voice_inputs", attempt_id="codex", call_id="another")
        send(3, kind="voice_inputs", attempt_id="another", call_id="call")
        if h.done.wait(.85):
            return
        h.target = time.monotonic()
        send(4, kind="voice_inputs", attempt_id="codex", call_id="call")
        h.done.wait(15)

    def do_POST(self):
        h = self.server
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        op = self.path.rsplit("/", 1)[1]
        if op == "heartbeat":
            h.beats.append(req["capabilities"])
            return self.reply(dict(voice_inputs_v1=True, turns_at_once=1))
        if op == "claim" and not h.claimed:
            if not h.stream.wait(5):
                return self.reply({})
            h.claimed = True
            meeting = dict(voice_call="call", notes_stamp="")
            msg = dict(sender_id="keeper", body="primer\n\nwarmup", refs=dict(live_meeting=meeting))
            return self.reply(dict(attempt=dict(bot="voice", id="codex", config=dict(runtime="codex"),
                lease_seconds=90, run_header="run header", message=msg)))
        if op == "started":
            h.starts.append(req)
            (h.fake / "codex-ack").touch()
        if op.startswith("inputs"):
            h.phases.append(op)
            state = {}
            if op == "inputs?voice=ready":
                h.ready.append(time.monotonic())
                count = len(h.ready)
                if count == 1:
                    h.idle.set()
                elif count == 2:
                    state["turn"] = dict(id="spoken", text="first", notes="agenda")
                elif count == 3:
                    # Force the local call creation and empty answer to be
                    # separated. No second push. Keep the 3 s idle backstop.
                    time.sleep(.35)
                    h.answered = time.monotonic()
                else:
                    state["closed"] = True
            elif op == "inputs?voice=busy" and len(h.ready) == 2:
                state["turn"] = dict(id="spoken")
            return self.reply(dict(call_voice=state))
        if op == "events":
            for row in req["events"]:
                h.rows[row["seq"]] = row
            return self.reply(dict(ack_seq=req["events"][-1]["seq"]))
        if op == "complete":
            h.result = req
            self.reply({})
            h.done.set()
            return
        self.reply({})


with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
    root = Path(tmp)
    with ThreadingHTTPServer(("127.0.0.1", 0), VoiceHub) as hub:
        hub.stream, hub.idle, hub.done = Event(), Event(), Event()
        hub.beats, hub.starts, hub.ready, hub.phases, hub.rows = [], [], [], [], {}
        hub.claimed, hub.target = False, None
        hub.fake = root / "fake"
        hub.fake.mkdir()
        (hub.fake / "case").write_text("codex")
        (hub.fake / "codex.py").write_text(CODEX)
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="voice", token="synthetic",
                   capacity=1, projects_dir="projects", synthetic_events=True)
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root,
                                 "--binary", Path(sys.argv[1]).resolve(), "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(18), (hub.phases, proc.poll())
        finally:
            hub.done.set()
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
        for beat in hub.beats:
            assert {"voice_sessions_v1", "voice_session_resume_v1", "voice_inputs_v1"} <= set(beat)
        assert len(hub.starts) == 1 and hub.result["outcome"] == "completed", hub.phases
        assert hub.target is not None and len(hub.ready) == 4, hub.phases
        assert all(phase in ("inputs?voice=ready", "inputs?voice=busy") for phase in hub.phases)
        delay = hub.ready[1] - hub.target
        backup = hub.ready[3] - hub.ready[2]
        assert 0 <= delay < 1.5 and backup >= 2.9, (delay, backup)
        assert hub.ready[3] - hub.answered >= 2.9, (backup, hub.ready[3] - hub.answered)
        assert len(hub.rows) == hub.result["last_seq"]
        messages = [r["payload"] for r in hub.rows.values() if r["kind"] == "message"]
        assert len(messages) == 1 and messages[0]["voice_turn"] == "spoken"
        assert messages[0]["text"] == "Hello there" and messages[0]["final"]
        print("PASS voice targeted hint and backstop", round(delay, 3), round(backup, 3))
