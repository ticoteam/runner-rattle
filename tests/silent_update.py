"""Accelerated managed update across a silent Claude turn and 49 queued peers."""
from collections import Counter, defaultdict, deque
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, Lock
from time import monotonic, sleep

from restart import Endpoint, crash

BINARY = Path(sys.argv[1]).resolve()
OTHERS = [f"peer-{i}" for i in range(49)]
CLAUDE = r'''
import json, os, sys
from pathlib import Path
case = os.environ["TICO_FIXTURE_CASE"]
assert json.loads(sys.stdin.readline())["type"] == "user"
resume = "--resume" in sys.argv
assert resume == (case == "next"), (case, sys.argv)
if resume:
    assert sys.argv[sys.argv.index("--resume")+1] == "session-qa"
with (Path.home() / "launches").open("a") as f:
    print(case, file=f)
def emit(**data):
    print(json.dumps(data), flush=True)
emit(type="system", subtype="init", session_id="session-" + ("qa" if resume else case))
if case == "qa":
    emit(type="assistant", message=dict(id="partial", content=[dict(type="text", text="Checking release")]))
    for line in sys.stdin:
        if json.loads(line).get("request", {}).get("subtype") == "interrupt":
            emit(type="result", subtype="error_during_execution", is_error=True, result="interrupted")
            break
else:
    emit(type="result", subtype="success", result="Resumed." if resume else "Done.")
'''


class Fixture(ThreadingHTTPServer):
    request_queue_size = 128


class Updates(Endpoint):
    def do_GET(self):
        h = self.server
        if self.path.endswith("desired?kind=linux"):
            if h.reads >= 2 and "Checking release" in json.dumps(h.events["qa"]) and not h.change:
                with h.lock:
                    if not h.change:
                        h.change = monotonic()
                        h.queue.extend(OTHERS)
            return self.answer(dict(version="0.3.47" if h.change else "0.3.46",
                                    features=dict(runner_drain=True, planned_drain=True)))
        if self.path == "/status":
            if h.updates and not h.replaced:
                if h.resume:
                    return self.answer(dict(state="restarting", to="0.3.47"))
                return self.answer(dict(state="failed", to="v0.3.47", message="Synthetic failure"))
            return self.answer(dict(state="idle"))
        self.answer([])

    def do_POST(self):
        h = self.server
        data = self.rfile.read(int(self.headers["Content-Length"]))
        body = json.loads(data or b"{}")
        if self.path == "/update":
            h.updates.append((body, len(h.handbacks), monotonic()))
            if not h.resume:
                self.send_response(500)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            else:
                self.answer({})
            h.launched.set()
            return
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=8))
        if op == "claim":
            with h.lock:
                # Let one poll in flight finish while the follower observes the release.
                if h.change and not (h.replaced if h.resume else h.launched.is_set()):
                    if monotonic() - h.change >= .2:
                        h.violations.append("claim while draining")
                    return self.answer({})
                if not h.queue:
                    return self.answer({})
                key = h.queue.popleft()
            bot = "qa" if key == "next" else key
            cfg = dict(runtime="claude", harness="claude", session="bot", model="fixture",
                       stateless=key == "qa" and not h.resume)
            return self.answer(dict(attempt=dict(id=key, bot=bot, prompt="work", lease_seconds=90,
                config=cfg, conversation=dict(id="chat-" + bot), fixture_environment={"TICO_FIXTURE_CASE": key})))
        if op == "inputs":
            if aid == "qa":
                h.reads += 1
            return self.answer(dict(messages=[]))
        if op == "started":
            h.starts.append(aid)
        if op == "renew" and aid == "qa" and h.change:
            h.renewals += 1
        if op == "events":
            h.events[aid].extend(body["events"])
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "complete":
            if aid == "qa":
                h.handbacks.append((self.headers.get("Idempotency-Key"), data))
                if len(h.handbacks) == 1:
                    h.first = monotonic()
                    if body.get("yielded"):
                        h.queue.append("next")
                    if h.launched.wait(.4):
                        h.violations.append("updater passed in-flight completion")
                    self.close_connection = True
                    return
            if aid in h.done:
                h.violations.append("duplicate " + aid)
            h.done[aid] = body
        self.answer({})


def run(resume):
    with TemporaryDirectory(prefix="runner-rattle-update-", dir="/tmp") as temp, \
            Fixture(("127.0.0.1", 0), Updates) as h:
        root = Path(temp)
        h.resume, h.replaced, h.reads, h.renewals, h.change, h.first = resume, False, 0, 0, 0, 0
        h.queue, h.launched, h.lock = deque(["qa"]), Event(), Lock()
        h.starts, h.done, h.events, h.updates, h.handbacks, h.violations = [], {}, defaultdict(list), [], [], []
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        url = f"http://127.0.0.1:{h.server_port}"
        Thread(target=h.serve_forever, daemon=True).start()

        def start(version):
            (root / "runner.json").write_text(json.dumps(dict(url=url, runner_id="silent", capacity=8,
                kind="checkout", release=version, synthetic_updates=True, updater_url=url, update_poll_ms=100,
                synthetic_renew_ms=300, drain_timeout_seconds=1 if resume else 4)))
            return subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                "--binary", BINARY, "--root", root, "run"], stdout=subprocess.DEVNULL)

        expected = ["qa", *OTHERS] + (["next"] if resume else [])
        worker = start("0.3.46")
        try:
            assert h.launched.wait(24), (worker.poll(), h.reads, h.change, len(h.handbacks), h.violations)
            assert h.first - h.change >= (1 if resume else 4) and h.renewals, (h.first, h.change, h.renewals)
            assert h.updates[0][:2] == ({"version": "0.3.47"}, 1) and not h.violations, (h.updates, h.violations)
            if resume:
                crash(worker, BINARY)
                h.replaced = True
                worker = start("0.3.47")
            deadline = monotonic() + 55
            while len(h.done) < len(expected):
                assert worker.poll() is None and monotonic() < deadline, (len(h.done), h.starts, h.updates, h.violations)
                sleep(.03)
            db = root / "state-silent/runner.sqlite"
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
                while state.execute("SELECT count(*) FROM attempts WHERE phase='synced'").fetchone()[0] != len(expected):
                    assert worker.poll() is None and monotonic() < deadline
                    sleep(.03)
        finally:
            if worker.poll() is None:
                worker.terminate()
                assert worker.wait(timeout=12) == 0
            h.shutdown()
        assert len(h.updates) == 1 and not h.violations, (h.updates, h.violations)
        assert Counter(h.starts) == Counter(expected) == Counter((root / "launches").read_text().splitlines())
        assert len(h.handbacks) == 2 and h.handbacks[0] == h.handbacks[1] and h.handbacks[0][0] == "complete:qa"
        assert h.done["qa"]["outcome"] == "interrupted" and bool(h.done["qa"].get("yielded")) == resume
        assert ("queued to continue" if resume else "held for review") in json.dumps(h.events["qa"])
        for aid in expected:
            result = h.done[aid]
            assert [e["seq"] for e in h.events[aid]] == list(range(1, result["last_seq"] + 1)), aid
            if aid != "qa":
                assert result["outcome"] == "completed" and result["text"] == ("Resumed." if aid == "next" else "Done."), aid
        print("Silent update", "replacement" if resume else "failure", "QA seconds", round(h.first - h.change, 3),
              "peers", len(OTHERS), "starts", len(h.starts), "identical completion requests", len(h.handbacks))


for resumable in (True, False):
    run(resumable)
