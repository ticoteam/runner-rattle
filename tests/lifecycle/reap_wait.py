"""Finish a managed fake Codex turn whose cleanup is confirmed, late or failed."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import supervisor

from codex_child import CHILD

INCOMPLETE = "Codex process cleanup incomplete"
PHRASES = dict(timeout="Timed out", failed="Could not reap")


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value, status=200):
        content = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "claim":
            return self.reply(state.claim())
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=3))
        if op == "renew":
            return self.reply(state.renew(aid))
        if op == "started":
            state.starts.append((aid, state.released))
        if op == "events":
            state.record(aid, data["events"])
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "inputs":
            return self.reply(dict(messages=[]))
        if op == "complete":
            state.complete(aid, data)
        self.reply({})


class State:
    """One HTTP request at a time reaches these methods."""

    names = ["other", "first", "second"]

    def __init__(self, case, root):
        self.case, self.root, self.folder = case, root, root / "fake"
        self.claimed, self.starts, self.active, self.done = [], [], set(), {}
        self.launches, self.signals, self.reports, self.order = [], [], {}, []
        self.held = self.released = self.finished = False
        self.waits = 0
        self.closed_at = self.held_at = self.done_at = self.released_at = None
        self.deadline = time.monotonic() + 40

    def go(self, name):
        (self.folder / (name + ".go")).touch()

    def trace(self):
        return [json.loads(line) for line in (self.folder / "trace").read_text().splitlines()]

    def label(self):
        return (self.root / "state-handoff/warm/turn-first/lease-token").read_text()

    def claim(self):
        name = self.names[len(self.claimed)] if len(self.claimed) < len(self.names) else ""
        ready = dict(other=True, first="other" in self.active, second="first" in self.done)
        if not ready.get(name):
            return {}
        self.claimed.append(name)
        bot = "other" if name == "other" else "main"
        return dict(attempt=dict(
            id=name, bot=bot, thread_id=bot + "-kept", prompt=name, lease_seconds=60,
            config=dict(runtime="codex"), synthetic_lease=True, run_timings=True, run_timings_turn=True))

    def renew(self, aid):
        # Every lease stays valid. The first turn is only asked to stop.
        if aid == "first" and aid in self.active:
            return dict(stop=True, stop_reason="fixture stop", lease_seconds=60)
        if aid == "second" and self.held:
            self.waits += 1
            if self.waits >= 2:
                self.go("other")
        return dict(lease_seconds=60)

    def record(self, aid, events):
        for event in events:
            payload = event["payload"]
            if event["kind"] == "status" and payload.get("state") == "active":
                self.active.add(aid)
            if INCOMPLETE in str(payload.get("text", "")):
                assert event["kind"] == "diagnostic", event
                # A repeated upload keeps its sequence number.
                if (aid, event["seq"]) not in self.reports:
                    self.order.append("report")
                self.reports[aid, event["seq"]] = event

    def complete(self, aid, data):
        assert aid not in self.done, (self.case, aid, "completed twice")
        if aid == "first":
            self.done_at = time.monotonic()
            self.order.append("complete")
            # Held cases finish without the receipt. The control waits for it.
            assert (self.held, self.released) == ((False, True) if self.case == "normal" else (True, False)), (
                self.case, self.held, self.released)
        self.done[aid] = data
        if aid == "second" and self.case == "normal":
            self.go("other")
        self.finished = len(self.done) == len(self.names)


class HeldExit(supervisor.Processes):
    old = receipt = None

    def action(self, req):
        s = state
        assert time.monotonic() < s.deadline, (s.case, s.claimed, s.starts, list(s.done), s.waits, s.order)
        key = req.get("id", "")
        if req["op"] == "spawn" and key.startswith("turn-"):
            s.launches.append((key, s.released))
        if req["op"] == "close" and key == "turn-first":
            s.closed_at = s.closed_at or time.monotonic()
        if req["op"] == "signal" and key == "turn-first" and not s.finished:
            s.signals.append(req["signal"])
        if s.finished:
            self.stopping = True
        answer = super().action(req)
        if req["op"] == "spawn" and key == "turn-first":
            self.old = self.live[key]
        if req["op"] == "poll" and not s.finished:
            self.filter(answer)
        return answer

    def filter(self, answer):
        s, events = state, answer["events"]
        for item in events.copy():
            if item["id"] == "turn-first" and item["op"] == "exit":
                self.gone()
                if s.case == "normal":
                    s.released = True
                    continue
                self.receipt = item
                events.remove(item)
                s.held, s.held_at = True, time.monotonic()
                if s.case == "failed":
                    events.append(dict(op="reap_failed", id="turn-first"))
        if (self.receipt and "first" in s.done and "other" in s.done and s.waits >= 2
                and (s.case != "timeout" or time.monotonic() - s.held_at >= 6.5)):
            # The successor has renewed its lease but has no worker yet.
            assert "turn-second" not in [name for name, _ in s.launches], s.launches
            assert "second" not in [name for name, _ in s.starts], s.starts
            assert s.label() == "", (s.case, "finished attempt kept its label")
            events.append(self.receipt)
            self.receipt = None
            s.held, s.released, s.released_at = False, True, time.monotonic()
        elif self.receipt:
            answer["live"] += 1

    def gone(self):
        # The receipt follows the reaper's exit, so the worker and its helper
        # have both been collected, but the runner has not been told yet.
        assert self.old.returncode is not None
        assert "first" not in state.done, (state.case, "completed before cleanup was settled")
        _, _, worker, helper = next(row for row in state.trace() if row[:2] == ["main", "start"])
        for pid in (self.old.pid, worker, helper):
            assert not Path("/proc", str(pid)).exists(), (state.case, "process outlived its receipt")


def verify(s):
    rows = [row[1:] for row in s.trace() if row[0] == "main"]
    pids = [row[1] for row in rows if row[0] == "start"]
    prompts = [row[1:] for row in rows if row[0] == "prompt"]
    threads = [row[2] for row in rows if row[0] == "thread"]
    outcomes = {name: row["outcome"] for name, row in s.done.items()}
    assert outcomes == dict(other="completed", first="interrupted", second="completed"), (s.case, outcomes)
    assert s.released and not s.held and "KILL" in s.signals, (s.case, s.signals)
    expected = [("other", False), ("first", False), ("second", True)]
    assert s.starts == expected, (s.case, s.starts)
    assert s.launches == [("turn-" + name, ready) for name, ready in expected], (s.case, s.launches)
    assert len(pids) == 2 and pids[0] != pids[1], (s.case, rows)
    assert prompts == [[pids[0], "first"], [pids[1], "second"]], (s.case, prompts)
    assert threads == ["thread/start", "thread/resume"], (s.case, threads)
    assert s.done["second"]["timings"]["warm"] is False, s.case
    assert ["interrupt", pids[0], "first"] in rows, (s.case, rows)

    if s.case == "normal":
        assert s.order == ["complete"] and not s.reports, (s.order, s.reports)
        assert s.done_at - s.closed_at < 5, s.done_at - s.closed_at
        return
    # Exactly one report, uploaded before the completion that it explains.
    assert s.order == ["report", "complete"] and len(s.reports) == 1, (s.case, s.order, s.reports)
    (aid, _), event = next(iter(s.reports.items()))
    text = event["payload"]["text"]
    assert aid == "first" and [p for p in PHRASES.values() if p in text] == [PHRASES[s.case]], (s.case, aid, text)
    assert "leftover_processes" not in event and "leftover_processes" not in event["payload"], (s.case, event)
    assert s.waits >= 2 and s.done_at < s.released_at, (s.case, s.waits)
    if s.case == "timeout":
        # The close request is the earliest sign of cleanup seen from outside.
        elapsed = s.done_at - s.closed_at
        assert 5 <= elapsed <= 9, elapsed
        assert s.released_at - s.held_at > 6, s.released_at - s.held_at
    else:
        # A failed wait is reported at once instead of at the deadline.
        assert s.done_at - s.held_at < 3, s.done_at - s.held_at


supervisor.Processes = HeldExit
binary = str(Path(sys.argv[1]).resolve())
for case in ("normal", "timeout", "failed"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-reap-", dir="/tmp") as tmp:
        state = State(case, Path(tmp))
        state.folder.mkdir()
        (state.folder / "codex.py").write_text(CHILD)
        (state.folder / "closes").touch()
        state.go("second")
        with HTTPServer(("127.0.0.1", 0), Hub) as hub:
            # The runner id also names the state folder read by State.label.
            (state.root / "runner.json").write_text(json.dumps(dict(
                url=f"http://127.0.0.1:{hub.server_port}", runner_id="handoff", projects_dir="projects",
                keep_warm=True, capacity=3, synthetic_renew_ms=75)))
            worker = threading.Thread(target=hub.serve_forever, daemon=True)
            worker.start()
            sys.argv = [sys.argv[0], "--root", tmp, "--binary", binary, "run"]
            try:
                assert supervisor.main() == 0 and state.finished, (case, list(state.done), state.order)
            finally:
                hub.shutdown()
                worker.join(timeout=5)
        verify(state)
    print("Codex cleanup", dict(normal="confirmed before completion", timeout="reported after six seconds",
                                failed="reported as soon as the wait failed")[case])
