"""A real three-place gate with six live reservations and a human arrival."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Event
import time
from restart import Endpoint

assert __debug__
order = ("one", "two", "routine", "keeper", "person", "carried")
PI = r'''
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["HOME"])
for line in sys.stdin:
    obj = json.loads(line)
    if obj.get("type") != "prompt":
        continue
    job, = [key for key in ("one", "two", "routine", "keeper", "person", "carried")
            if "fixture-" + key + "-request" in obj["message"]]
    (root / ("started-" + job)).touch(exist_ok=False)
    while not (root / ("release-" + job)).exists():
        time.sleep(.02)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content=job))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
'''


class Handler(Endpoint):
    def do_GET(self):
        if not self.path.startswith("/api/v2/runners/me/events?"):
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
        self.wfile.flush()
        if self.server.raise_limit.wait(12):
            self.wfile.write(b'id: 2\nevent: runner\ndata: {"kind":"capacity"}\n\n')
            self.wfile.flush()
            self.server.finished.wait(15)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        aid, path = self.path.split("/")[-2:]
        if path == "heartbeat":
            limit = 1 if h.dynamic and not h.raise_limit.is_set() else 3
            h.reports.append((data["capacity"], limit))
            return self.answer(dict(turns_at_once=limit, start_places=True))
        if path == "claim" and h.count < (3 if h.dynamic else len(order)):
            key = order[h.count]
            h.count += 1
            message = dict(from_actor="bot:ops", body="fixture-" + key + "-request")
            if key == "person" or h.dynamic:
                message["from_actor"] = "human:fixture"
            if key in ("keeper", "carried"):
                message.update(from_actor="keeper", sender_id="keeper", refs={"from": "human:fixture"})
                if key == "carried":
                    message["refs"]["carries"] = "message"
            return self.answer(dict(attempt=dict(id=key, bot="bot-" + key, lease_seconds=90,
                start_reservation_seconds=180, config=dict(runtime="pi"), message=message)))
        if aid in order:
            if path == "start-place":
                h.asked.append(aid)
                return self.answer(dict(reserved=True))
            if path == "started":
                h.ack.append(aid)
            if path == "renew":
                h.renewed.add(aid)
            if path == "events":
                return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
            if path == "complete":
                h.done[aid] = data
        self.answer({})


def run(root, h, dynamic):
    h.asked, h.ack, h.renewed, h.done, h.count = [], [], set(), {}, 0
    h.dynamic, h.raise_limit, h.finished, h.reports = dynamic, Event(), Event(), []
    Thread(target=h.serve_forever, daemon=True).start()
    cfg = dict(runner_id="reserve", capacity=2 if dynamic else 3, synthetic_events=dynamic,
               projects_dir="projects", token="synthetic",
               url=f"http://127.0.0.1:{h.server_port}", synthetic_renew_ms=400)
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                             "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"],
                            stdout=subprocess.DEVNULL)

    def wait(predicate):
        end = time.monotonic() + 12
        while not predicate():
            assert proc.poll() is None and time.monotonic() < end, (h.count, h.ack, h.asked, sorted(h.done))
            time.sleep(.03)

    def started(job):
        return (root / ("started-" + job)).exists()

    def release(job):
        (root / ("release-" + job)).touch()

    try:
        if dynamic:
            wait(lambda: started("one") and h.renewed == {"one", "two"})
            # Pi checks its place at entry, host and thread preparation.
            # The started acknowledgment is sent only once per attempt.
            assert h.count == 2 and h.asked == ["one"] * 3 and h.ack == ["one"], (
                h.count, h.asked, h.ack, h.reports)
            h.raise_limit.set()
            wait(lambda: all(started(key) for key in order[:3]))
            assert not h.done and sorted(h.ack) == sorted(order[:3]), (h.done, h.ack)
            assert sorted(h.asked) == sorted(order[:3] * 3), h.asked
            assert h.reports[0] == (2, 1) and h.reports[-1] == (2, 3)
            for key in order[:3]:
                release(key)
            wait(lambda: len(h.done) == 3)
            for key, result in h.done.items():
                assert result["outcome"] == "completed" and result["text"] == key
            print("PASS machine capacity 2, owner limit 1 then 3, three simultaneous children", h.reports)
            return
        wait(lambda: all(started(k) for k in ("one", "two", "person")) and h.renewed == set(order))
        assert set(h.asked) == set(h.ack) == {"one", "two", "person"}
        release("person")
        wait(lambda: started("carried"))
        assert set(h.asked) == set(h.ack) == {"one", "two", "person", "carried"}
        # Keep the carrier running while two ordinary jobs compete for one opening.
        release("one")
        wait(lambda: "one" in h.done)
        assert "routine" not in h.asked and "keeper" not in h.asked
        release("two")
        wait(lambda: started("routine"))
        assert "keeper" not in h.asked
        release("routine")
        wait(lambda: started("keeper"))
        release("keeper")
        release("carried")
        wait(lambda: len(h.done) == len(order))
        assert sorted(h.ack) == sorted(order)
        for key, result in h.done.items():
            assert result["outcome"] == "completed" and result["text"] == key, key
        print("PASS six claimed and renewed, two routine places, direct then carried person, six unique starts")
    finally:
        h.finished.set()
        for key in order:
            release(key)
        proc.terminate()
        assert proc.wait(timeout=10) == 0
        h.shutdown()


for dynamic in (False, True):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
            run(Path(temp), hub, dynamic)
