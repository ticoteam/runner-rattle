"""An external fixture owner replaces a drained runner, without installing anything."""
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from restart import Endpoint

assert __debug__
PI = r'''
import json, sys, time
from pathlib import Path
home = Path.home()
for line in sys.stdin:
    if json.loads(line)["type"] != "prompt":
        continue
    (home / "active").touch(exist_ok=False)
    while not (home / "finish").exists():
        time.sleep(.02)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="kept"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
'''


class Restart(Endpoint):
    def do_POST(self):
        h = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        op = self.path.split("/")[-1]
        if op == "heartbeat":
            h.beats.append(body)
            if h.replaced:
                h.ready.set()
                return self.answer(dict(restart=True, runner_drain=True))
            if "restart" in body:
                h.refused = body
                msg = dict(error=dict(code="validation", detail="body.restart: Extra inputs are not permitted"))
                raw = json.dumps(msg).encode()
                self.send_response(422)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if h.refused:
                h.accepted = body
                h.draining.set()
                return self.answer(dict(restart=False, runner_drain=True))
            active = (h.root / "active").exists()
            if active:
                h.requested = datetime.now(timezone.utc).replace(microsecond=0)
            return self.answer(dict(restart=active, runner_drain=True, turns_at_once=2))
        if op == "claim":
            if h.replaced:
                h.resumed.set()
                return self.answer({})
            if h.draining.is_set():
                h.late += 1
            if not h.sent:
                h.sent = True
                return self.answer(dict(attempt=dict(id="job", bot="demo", prompt="run",
                    lease_seconds=90, config=dict(runtime="pi"))))
        if op == "started":
            h.starts.append(body)
        if op == "events":
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "complete":
            h.done.append(body)
        self.answer({})


def run(binary):
    with TemporaryDirectory(prefix="runner-rattle-restart-", dir="/tmp") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Restart) as h:
        root = h.root = Path(temp)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        h.beats, h.starts, h.done, h.refused, h.late = [], [], [], {}, 0
        h.draining, h.ready, h.resumed = Event(), Event(), Event()
        h.sent = h.replaced = False
        Thread(target=h.serve_forever, daemon=True).start()

        def launch(owned):
            (root / "runner.json").write_text(json.dumps(dict(runner_id="owner", capacity=2,
                url=f"http://127.0.0.1:{h.server_port}", synthetic_restart=owned)))
            return subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                "--binary", binary, "--root", root, "run"], stdout=subprocess.PIPE, text=True)

        proc = launch(True)
        try:
            assert h.draining.wait(22), (proc.poll(), len(h.beats), h.starts, h.done)
            earlier = h.refused.copy()
            stamp = earlier.pop("restart")["since"]
            assert h.requested <= datetime.fromisoformat(stamp) <= datetime.now(timezone.utc)
            assert earlier == h.accepted and not h.done and proc.poll() is None
            assert not any("restart" in b for b in h.beats[:-2])
            assert not h.resumed.wait(.7)
            (root / "finish").touch()
            out, _ = proc.communicate(timeout=12)
            assert proc.returncode == 0 and json.loads(out) == dict(finished=1, restart_since=stamp)
            assert h.late == 0 and len(h.starts) == len(h.done) == 1
            assert h.done[0]["outcome"] == "completed" and h.done[0]["text"] == "kept"
            h.replaced = True
            proc = launch(False)
            assert h.ready.wait(6) and h.resumed.wait(6) and proc.poll() is None
            assert "restart" not in h.beats[-1]
            proc.terminate()
            out, _ = proc.communicate(timeout=8)
            assert proc.returncode == 0 and json.loads(out) == dict(finished=0)
            print("Restart request, exact 422 rollback, active completion, replacement and unsupervised refusal passed")
        finally:
            if proc.poll() is None:
                (root / "finish").touch()
                proc.terminate()
                proc.wait(timeout=10)
            h.shutdown()


run(Path(sys.argv[1]).resolve())
