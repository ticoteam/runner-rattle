"""Exercise admission before and after allocation under changing Linux samples."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time

from restart import Endpoint

assert __debug__
BIN = Path(sys.argv[1]).resolve()
ROOT = Path(__file__).resolve().parents[1]

PREAMBLE = r'''
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["HOME"])
def emit(**args):
    print(json.dumps(args), flush=True)
def mark(name):
    (root / name).write_text(str(time.monotonic()))
def launch(runtime):
    with (root / "processes").open("a") as f:
        print(runtime, os.getpid(), file=f, flush=True)
'''

PI = PREAMBLE + r'''
launch("pi")
mark("primary")
for line in sys.stdin:
    if json.loads(line)["type"] != "prompt":
        continue
    if (root / "held-pi").exists():
        time.sleep(1.55)
        mark("under-pressure")
        emit(type="message_end", message=dict(role="assistant", content="success"))
    elif (root / "fallback").exists():
        time.sleep(1.55)
        mark("limit")
        emit(type="message_end", message=dict(role="assistant", stopReason="error", errorMessage="usage limit"))
    else:
        emit(type="message_end", message=dict(role="assistant", content="success"))
    emit(type="agent_settled")
'''

CLAUDE = PREAMBLE + r'''
launch("claude")
mark("secondary")
for line in sys.stdin:
    if json.loads(line)["type"] == "user":
        emit(type="result", result="recovered", is_error=False)
'''

CODEX = PREAMBLE + r'''
launch("codex")
mark("primary")
for line in sys.stdin:
    row = json.loads(line)
    if row["method"] == "initialize":
        emit(id=row["id"], result={})
    if row["method"] == "thread/start":
        time.sleep(1.55)
        emit(id=row["id"], result=dict(thread=dict(id="prepared")))
    if row["method"] == "turn/start":
        mark("prompt")
        emit(id=row["id"], result=dict(turn=dict(id="one")))
        emit(method="turn/started", params=dict(threadId="prepared", turn=dict(id="one")))
        emit(method="turn/completed", params=dict(threadId="prepared", turn=dict(id="one", status="completed")))
'''


class Handler(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        name = self.path.split("/")[-1]
        now = time.monotonic()
        h.calls.append((name, now, body))
        if name == "heartbeat":
            return self.answer(dict(turns_at_once=1, performance=True, start_places=True,
                                    features=dict(load_snapshot=True)))
        if name == "claim" and not h.claimed:
            h.claimed = True
            return self.answer(dict(attempt=h.claim))
        if name == "renew" and h.case == "legacy":
            return self.answer(dict(stop=True))
        if name == "start-place":
            if h.case == "pending" and not h.delayed:
                h.delayed = True
                time.sleep(1.55)
            return self.answer(dict(reserved="waiting" not in body))
        if name == "events":
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        self.answer({})
        if name == "complete":
            h.done.set()


def exercise(case, root, h):
    h.case, h.claimed, h.calls, h.done, h.delayed = case, False, [], Event(), False
    runtime = "codex" if case == "allocated" else "pi"
    config = dict(runtime=runtime, harness=runtime, model="synthetic")
    if case.startswith("held-"):
        config.update(runtime="claude", harness="claude", primary_held="2099-01-01T00:00:00Z",
                      fallback=dict(harness=case[5:], model="synthetic-fallback"))
        (root / case).touch()
    if case == "fallback":
        config["fallback"] = dict(harness="claude", model="synthetic")
        (root / "fallback").touch()
    h.claim = dict(id=case, bot="demo", config=config, lease_seconds=90, message=dict(body="test"))
    if case != "legacy":
        h.claim.update(start_reserved=case != "pending" and not case.startswith("held-"),
                       start_reservation_seconds=180)

    # Only the health sampler sees these changing readings. Lease renewal,
    # admission and provider activity all use real elapsed time.
    levels = [(0, 98)] if case == "legacy" else [(0, 70), (1200, 98), (2300, 82), (3600, 79)]
    samples = [dict(at_ms=ms, meminfo=f"MemTotal: 1000 kB\nMemAvailable: {10*(100-pct)} kB", cores=2)
               for ms, pct in levels]
    cfg = dict(url=f"http://127.0.0.1:{h.server_port}", token="synthetic", runner_id="pressure",
               capacity=1, projects_dir="projects", synthetic_renew_ms=400,
               synthetic_health=dict(samples=samples, epoch=1704067200))
    (root / "runner.json").write_text(json.dumps(cfg))
    fake = root / "fake"
    fake.mkdir()
    for name, script in (("pi", PI), ("claude", CLAUDE), ("codex", CODEX)):
        (fake / (name + ".py")).write_text(script)
    Thread(target=h.serve_forever, daemon=True).start()
    origin = time.monotonic()
    runner = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root,
                               "--binary", BIN, "run"], stdout=subprocess.DEVNULL)
    try:
        assert h.done.wait(16), (case, [k for k, _, _ in h.calls][-10:])
    finally:
        runner.terminate()
        assert runner.wait(timeout=10) == 0
        h.shutdown()

    def calls(name):
        return [(t-origin, b) for k, t, b in h.calls if k == name]
    def stamp(name):
        return float((root / name).read_text()) - origin
    starts, places = calls("started"), calls("start-place")
    [(end, done)] = calls("complete")
    if case == "legacy":
        assert done["outcome"] == "interrupted" and calls("renew")
        assert not places and not starts and not (root / "primary").exists()
    else:
        [(at, started)] = starts
        assert done["outcome"] == "completed", (case, done.get("error"))
        if case == "pending":
            waits = [b["waiting"] for _, b in places if "waiting" in b]
            assert waits[:2] == ["computer busy: memory 98%", "computer busy: memory 82%"], waits
            assert not places[0][1] and not places[-1][1] and places[-1][0] >= 3.6
            assert stamp("primary") >= at >= 3.6
        if case.startswith("held-"):
            [(actual, pid)] = [line.split() for line in (root / "processes").read_text().splitlines()]
            assert actual == case[5:] and int(pid) > 0
            assert done["primary_held"] and done["fallback"] == actual
            assert places and all("waiting" not in row and t <= at for t, row in places)
            if actual == "pi":
                # Pi starts its process on the first prompt, after /started.
                assert "harness_allocated" not in started and stamp("primary") >= at
                assert any(stamp("primary") < t < stamp("under-pressure") for t, _ in calls("renew"))
                assert done["text"] == "success"
            else:
                assert stamp("primary") < at and any(row.get("harness_allocated") for _, row in places)
        if case in ("allocated", "held-codex"):
            assert started["harness_allocated"] and started["thread_id"] == "prepared"
            assert started["load_snapshot"]["mem_pct"] >= 82 and stamp("prompt") >= at
            assert all("waiting" not in row for _, row in places)
        if case == "fallback":
            assert at < stamp("limit") < 2.3 and stamp("secondary") >= 3.6
            assert all(t < at for t, _ in places)
            assert any(stamp("limit") < t < stamp("secondary") for t, _ in calls("renew"))
            assert done["fallback"] == "claude" and done["text"] == "recovered"
    print("PASS pressure", case, "places", len(places), "starts", len(starts),
          "renewals", len(calls("renew")), "elapsed", round(end, 3), flush=True)


for case in ("legacy", "pending", "allocated", "fallback", "held-pi", "held-codex"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
            exercise(case, Path(tmp), hub)
