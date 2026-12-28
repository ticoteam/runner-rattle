"""A real three-place gate with six live reservations and a human arrival."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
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
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        aid, path = self.path.split("/")[-2:]
        if path == "heartbeat":
            return self.answer(dict(turns_at_once=3, start_places=True))
        if path == "claim" and h.count < len(order):
            key = order[h.count]
            h.count += 1
            message = dict(from_actor="bot:ops", body="fixture-" + key + "-request")
            if key == "person":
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


def run(root, h):
    h.asked, h.ack, h.renewed, h.done, h.count = [], [], set(), {}, 0
    Thread(target=h.serve_forever, daemon=True).start()
    cfg = dict(runner_id="reserve", capacity=3, projects_dir="projects", token="synthetic",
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
        for key in order:
            release(key)
        proc.terminate()
        assert proc.wait(timeout=10) == 0
        h.shutdown()


with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        run(Path(temp), hub)
