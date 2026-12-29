"""An outstanding claim must yield to both maintenance and a finishing lane."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time

from restart import Endpoint, PI


class Hub(Endpoint):
    def do_GET(self):
        h = self.server
        if self.path.endswith("/runners/assignments"):
            h.reads += 1
            return self.answer([])
        if not self.path.startswith("/api/v2/runners/me/events?"):
            return self.answer([])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1,"release":"fixture"}\n\n')
        self.wfile.flush()
        if h.hold.wait(8):
            self.wfile.write(b'id: 2\nevent: runner\ndata: {"seq":2,"kind":"capacity"}\n\n')
            self.wfile.flush()
        h.quit.wait(15)

    def do_POST(self):
        h = self.server
        name = self.path.split("/")[-1]
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if name == "heartbeat":
            if h.hold.is_set():
                h.maintained.set()
            return self.answer(dict(turns_at_once=2))
        if name == "claim":
            if h.reads < 2:
                return self.answer({})
            h.calls.append((time.monotonic(), self.headers["Idempotency-Key"], data))
            if len(h.calls) == 1:
                return self.answer(dict(attempt=dict(id="first", bot="demo", prompt="fixture",
                                                      lease_seconds=90, config=dict(runtime="pi"))))
            if len(h.calls) == 2:
                h.hold.set()
                if not h.release.wait(8):
                    h.expired = True
                h.answered = time.monotonic()
            else:
                h.again.set()
            return self.answer({})
        if name == "events":
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if name == "started":
            h.starts += 1
        if name == "complete":
            h.outcomes.append(data["outcome"])
            self.answer({})
            h.done.set()
            return
        self.answer({})


def exercise(root, h):
    h.hold, h.release, h.maintained, h.again, h.done, h.quit = (Event() for _ in range(6))
    h.outcomes, h.calls, h.reads, h.starts, h.expired = [], [], 0, 0, False
    cfg = dict(runner_id="fair", capacity=2, synthetic_events=True, projects_dir="projects",
               url=f"http://127.0.0.1:{h.server_port}", token="synthetic")
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    Thread(target=h.serve_forever, daemon=True).start()
    runner = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                               "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"],
                              stdout=subprocess.DEVNULL)
    try:
        assert h.hold.wait(8), (runner.poll(), h.reads, len(h.calls))
        assert h.maintained.wait(3), "no heartbeat while claim held"
        (root / "append").touch()
        assert h.done.wait(3), "no completion while claim held"
        time.sleep(max(.2, 1.05 - (time.monotonic() - h.calls[1][0])))
        assert len(h.calls) == 2 and not h.expired
        h.release.set()
        assert h.again.wait(1), "late empty response installed idle backoff"
        first, held, fresh = h.calls
        assert held[2]["busy_lanes"] and not fresh[2]["busy_lanes"]
        assert len({first[1], held[1], fresh[1]}) == 3
        assert h.outcomes == ["completed"] and h.starts == 1
        assert (root / "starts").read_text().splitlines() == ["started"]
        print("PASS pending claim and maintenance, freed lane reasked in ms",
              round((fresh[0] - h.answered) * 1000, 2), flush=True)
    finally:
        h.release.set()
        runner.terminate()
        h.quit.set()
        assert runner.wait(timeout=10) == 0
        h.shutdown()


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        exercise(Path(folder), server)
