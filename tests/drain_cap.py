"""Only a session that can continue its own work may yield after acting."""
from collections import Counter
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

from restart import Endpoint

assert __debug__
HELD = {"fallback", "stateless", "beside"}
REQUEUE = {"first", "ordinary"}
ACTIVE = HELD | REQUEUE
ORDER = ["seed", *sorted(ACTIVE)]

CLAUDE = r'''
import json, os, sys
from pathlib import Path
root = Path.home()
case = os.environ["TICO_FIXTURE_CASE"]
assert "--resume" not in sys.argv
def emit(**row):
    print(json.dumps(row), flush=True)
assert json.loads(sys.stdin.readline())["type"] == "user"
(root / ("acted-" + case)).touch(exist_ok=False)
emit(type="system", subtype="init", session_id="session-" + case)
if case == "seed":
    emit(type="result", result="first turn")
else:
    emit(type="assistant", message=dict(id="message", content=[dict(type="text", text="partial-" + case)]))
    for line in sys.stdin:
        row = json.loads(line)
        if row.get("request", {}).get("subtype") == "interrupt":
            (root / ("interrupt-" + case)).touch(exist_ok=False)
            emit(type="result", subtype="error_during_execution", is_error=True, result="interrupted")
            break
'''


def attempt(key):
    cfg = dict(runtime="claude", harness="claude", session="bot", model="fixture")
    if key == "stateless":
        cfg["stateless"] = True
    if key == "fallback":
        cfg.update(runtime="pi", harness="pi", primary_held="2099-01-01T00:00:00Z",
                   fallback=dict(harness="claude", model="synthetic"))
    bot = "beside" if key == "seed" else key
    return dict(id=key, bot=bot, lease_seconds=120, config=cfg, conversation=dict(id="chat-" + bot),
                fresh_session=key in ("first", "beside"), prompt="work", fixture_environment={"TICO_FIXTURE_CASE": key})


class Updates(Endpoint):
    def do_GET(self):
        h = self.server
        if self.path.endswith("desired?kind=linux"):
            new = h.blocked == ACTIVE and all("partial-" + k in json.dumps(h.rows[k]) for k in ACTIVE)
            if new and not h.drain:
                h.drain = time.monotonic()
            return self.answer(dict(version="0.3.47" if new else "0.3.46",
                                    features=dict(runner_drain=True, planned_drain=True)))
        if self.path == "/status":
            return self.answer(dict(state="healthy", to="0.3.46"))
        self.answer([])

    def do_POST(self):
        h = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path == "/update":
            h.launches.append(body)
            return self.answer({})
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=8))
        if op == "claim" and h.todo and (h.todo[0] == "seed" or "seed" in h.done):
            return self.answer(dict(attempt=attempt(h.todo.pop(0))))
        if op == "started":
            h.starts.append(aid)
        if op == "inputs" and aid in ACTIVE:
            h.inputs[aid] += 1
            if h.inputs[aid] >= 2:
                h.blocked.add(aid)
                if not h.release.wait(20):
                    h.expired.add(aid)
            try:
                return self.answer(dict(messages=[]))
            except (BrokenPipeError, ConnectionResetError):
                return
        if op == "events":
            h.rows[aid].extend(body["events"])
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "renew" and h.drain:
            h.renewed.add(aid)
        if op == "complete":
            if aid in h.done:
                h.duplicates.add(aid)
            h.done[aid] = body
        self.answer({})


def run(binary):
    with TemporaryDirectory(prefix="runner-rattle-drain-", dir="/tmp") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Updates) as h:
        root = Path(temp)
        h.starts, h.todo, h.done, h.rows = [], ORDER.copy(), {}, {k: [] for k in ORDER}
        h.blocked, h.expired, h.duplicates, h.renewed = set(), set(), set(), set()
        h.launches, h.inputs, h.release, h.drain = [], Counter(), Event(), 0
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        url = f"http://127.0.0.1:{h.server_port}"
        (root / "runner.json").write_text(json.dumps(dict(url=url, runner_id="cap", capacity=8,
            kind="checkout", release="0.3.46", synthetic_updates=True, updater_url=url, update_poll_ms=100,
            synthetic_renew_ms=300, drain_timeout_seconds=1)))
        Thread(target=h.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
            "--binary", binary, "--root", root, "run"], stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 19
            while len(h.done) < len(ORDER):
                assert proc.poll() is None and time.monotonic() < deadline, (
                    h.starts, h.inputs, h.blocked, h.drain, h.done, {k: len(v) for k, v in h.rows.items()})
                time.sleep(.02)
            elapsed = time.monotonic() - h.drain
            # The HTTP timeout is ten seconds. Only the drain deadline
            # should determine how long these five polls delay shutdown.
            assert h.drain and 1 <= elapsed < 5, elapsed
            h.release.set()
            proc.terminate()
            assert proc.wait(timeout=10) == 0
        finally:
            h.release.set()
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            h.shutdown()
        assert not h.duplicates and not h.expired and h.renewed == ACTIVE, (h.duplicates, h.expired, h.renewed)
        assert sorted(h.starts) == sorted(ORDER)
        assert all((root / ("acted-" + k)).exists() for k in ORDER)
        assert any(r["payload"].get("fallback") == "claude" for r in h.rows["fallback"])
        print("drain cap", round(elapsed, 3), {k: (r["outcome"], r.get("yielded")) for k, r in h.done.items()},
              "blocked", sorted(h.blocked), "renewals", sorted(h.renewed), flush=True)
        db = root / "state-cap/runner.sqlite"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
            saved = dict(state.execute("SELECT bot,thread FROM sessions"))
            assert saved.get("beside") == "session-seed" and "stateless" not in saved, saved
            for key in REQUEUE:
                assert saved.get(key) == "session-" + key, saved
            for key in ACTIVE:
                result = h.done[key]
                assert result["outcome"] == "interrupted" and not result.get("retryable")
                assert bool(result.get("yielded")) == (key in REQUEUE), key
                assert state.execute("SELECT phase,ack FROM attempts WHERE id=?", (key,)).fetchone() == (
                    "synced", result["last_seq"])
                assert [e["seq"] for e in h.rows[key]] == list(range(1, result["last_seq"] + 1))
                marked = [e for e in h.rows[key] if "held for review instead of queued" in e["payload"].get("text", "")]
                assert [e["kind"] for e in marked] == (["diagnostic"] if key in HELD else []), key
                assert sum("yielded" in e["payload"] for e in h.rows[key]) == int(key in REQUEUE)


run(Path(sys.argv[1]).resolve())
