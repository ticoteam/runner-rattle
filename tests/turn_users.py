"""Concurrent turn admission with synthetic labels, never OS users."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

from restart import Endpoint

assert __debug__
PI = r'''
import fcntl, json, os, sys, time
from pathlib import Path
home = Path.home()
label = os.environ["TICO_FIXTURE_TURN_USER"]
guard = (home / ("label-" + label)).open("a")
try:
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    (home / "overlap").touch()
    raise
with (home / "launched").open("a") as log:
    print(label, file=log)
for line in sys.stdin:
    if json.loads(line).get("type") != "prompt":
        continue
    with (home / "prompted").open("a") as log:
        print(label, file=log)
    while not (home / "release").exists():
        time.sleep(.01)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="done-"+label))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
'''


class Hub(Endpoint):
    def do_POST(self):
        h = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=3, start_places=True))
        if op == "claim" and len(h.claimed) < h.count:
            if h.claimed and not h.second:
                return self.answer({})
            key = ("one", "two")[len(h.claimed)]
            h.claimed.append(key)
            bot = "same" if h.mode == "reuse" else key
            return self.answer(dict(attempt=dict(id=key, bot=bot, thread_id="session-"+bot,
                config=dict(runtime="pi"), lease_seconds=90, start_reservation_seconds=180,
                fixture_environment={"TICO_FIXTURE_TURN_USER": "spoofed"}, prompt="hello")))
        if op == "start-place":
            h.places[aid].append(body)
            if "waiting" in body:
                return self.answer(dict(waiting=True))
            return self.answer(dict(reserved=True))
        if op == "started":
            h.started.append(aid)
        if op == "renew":
            h.renewed.add(aid)
        if op == "events":
            h.events[aid].extend(body["events"])
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "complete":
            h.done.append((aid, body))
        self.answer({})


def run(binary, mode):
    with TemporaryDirectory(prefix="runner-rattle-users-", dir="/tmp") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as h:
        root = Path(temp)
        h.mode, h.second, h.count = mode, False, 1 if mode == "missing" else 2
        h.claimed, h.started, h.done, h.renewed = [], [], [], set()
        h.places, h.events = (dict(one=[], two=[]) for _ in range(2))
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        (root / "runner.json").write_text(json.dumps(dict(runner_id="users", capacity=3,
            projects_dir="projects", url=f"http://127.0.0.1:{h.server_port}", synthetic_renew_ms=400,
            keep_warm=mode in ("evict", "reuse"), synthetic_turn_users=0 if mode == "missing" else 1)))
        Thread(target=h.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
            "--root", root, "--binary", binary, "run"], stdout=subprocess.DEVNULL)

        def wait(predicate):
            deadline = time.monotonic() + 15
            while not predicate():
                assert proc.poll() is None and time.monotonic() < deadline, (
                    mode, h.claimed, h.started, h.places, h.done, h.renewed)
                time.sleep(.02)

        try:
            if mode == "busy":
                wait(lambda: (root / "prompted").exists())
                h.second = True
                wait(lambda: sum("waiting" in p for p in h.places["two"]) >= 2 and "two" in h.renewed)
                assert not h.done and h.started == ["one"]
            (root / "release").touch()
            if mode in ("evict", "reuse"):
                wait(lambda: len(h.done) == 1)
                assert h.done[0][1]["outcome"] == "completed"
                h.second = True
            wait(lambda: len(h.done) == h.count)
            proc.terminate()
            assert proc.wait(timeout=10) == 0
        finally:
            if proc.poll() is None:
                (root / "release").touch()
                proc.terminate()
                proc.wait(timeout=10)
            h.shutdown()
        print("turn users", mode, h.started, h.places, [row["outcome"] for _, row in h.done], flush=True)
        assert len(h.done) == h.count == len(dict(h.done))
        db = root / "state-users/runner.sqlite"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
            for aid, result in h.done:
                assert state.execute("SELECT phase,ack FROM attempts WHERE id=?", (aid,)).fetchone() == (
                    "synced", result["last_seq"])
                assert [e["seq"] for e in h.events[aid]] == list(range(1, result["last_seq"] + 1))
        if mode == "missing":
            assert not h.started and not (root / "launched").exists()
            result = h.done[0][1]
            assert result["outcome"] == "failed" and result.get("retryable", False) is False
            assert "(not_isolated)" in result["text"]
            assert any(e["kind"] == "error" and "(not_isolated)" in json.dumps(e) for e in h.events["one"])
            return
        assert h.started == ["one", "two"] and not (root / "overlap").exists()
        assert (root / "launched").read_text().splitlines() == ["10100"] * (1 if mode == "reuse" else 2)
        assert (root / "prompted").read_text().splitlines() == ["10100"] * 2
        assert all(r["outcome"] == "completed" and r["text"] == "done-10100" for _, r in h.done)
        calls = h.places["two"]
        if mode == "busy":
            waits = [i for i, p in enumerate(calls) if "waiting" in p]
            assert len(waits) >= 2
            for index in waits:
                assert calls[index] == {"waiting": "Docker turn user"} and calls[index+1] == {}
        else:
            assert not any("waiting" in p for p in calls)
            assert any(p.get("harness_allocated") for p in calls) == (mode == "reuse")


for scenario in ("missing", "busy", "evict", "reuse"):
    run(Path(sys.argv[1]).resolve(), scenario)
