"""Configured upload retry delay through the supervisor, runner and a loopback hub."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
import time

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
from restart import Endpoint, PI

assert __debug__
SUPERVISOR = HERE.parents[2] / "supervisor.py"
FIELD = "upload_retry_ms"
# Raw JSON, so the runner sees each number exactly as written here.
INVALID = ["0", "49", "60001", "-1", "1.5", "1000.0", "1e3", "18446744073709551616",
           "null", "true", '"1000"', '""', "[1000]", "{}"]


class Hub(ThreadingHTTPServer):
    def __init__(self, plan):
        super().__init__(("127.0.0.1", 0), RetryHandler)
        # Outcomes for the first request of each kind. An empty list means accept.
        self.plan = {kind: list(steps) for kind, steps in plan.items()}
        self.guard = Lock()
        self.target, self.stored = {}, {}
        self.uploads, self.starts, self.calls = [], [], []
        self.claimed = False
        self.root = None
        self.refused, self.delivered = Event(), Event()


class RetryHandler(Endpoint):
    def refuse(self):
        self.send_response(503)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_GET(self):
        self.server.calls.append(self.path)
        self.answer([])

    def do_POST(self):
        arrived = time.monotonic()
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        path, h = self.path[8:], self.server
        h.calls.append(path)
        if path == "runners/heartbeat":
            return self.answer(dict(turns_at_once=1))
        if path == "attempts/job/started":
            h.starts.append((arrived, self.headers["Idempotency-Key"], raw))
            if len(h.starts) == 1:
                # Delay the refusal so dispatch and receipt have distinct
                # deadlines, even when the worker is otherwise idle.
                time.sleep(.45)
                h.refused_start_at = time.monotonic()
                return self.refuse()
            return self.answer({})
        if path == "jobs/claim" and not h.claimed:
            h.claimed = True
            return self.answer(dict(attempt=dict(id="job", bot="demo", prompt="synthetic",
                                                 config=dict(runtime="pi"), lease_seconds=90)))
        if path not in ("attempts/job/events", "attempts/job/complete"):
            return self.answer({})
        kind, key = path.rsplit("/", 1)[1], self.headers["Idempotency-Key"]
        with h.guard:
            steps = h.plan[kind]
            failing = h.target.setdefault(kind, key) == key and steps
            step = steps.pop(0) if failing else "accept"
            if step != "refuse":
                # A repeated key must carry the bytes the hub already has.
                assert h.stored.setdefault(key, raw) == raw, "one key carried two payloads"
            h.uploads.append(dict(kind=kind, key=key, raw=raw, step=step, arrived=arrived,
                                  answered=time.monotonic()))
        if kind == "events":
            # Release later output while the first request is still failing.
            (h.root / "append").touch()
        if step == "refuse":
            self.refuse()
            if kind == "complete":
                h.refused.set()
        elif step == "lose":
            # Committed, but the runner never sees the answer.
            self.close_connection = True
        elif kind == "events":
            self.answer(dict(ack_seq=json.loads(raw)["events"][-1]["seq"]))
        else:
            self.answer({})
            h.delivered.set()


def configure(root, hub, raw=None):
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="retry", token="synthetic",
                  projects_dir="projects", capacity=1, capacity_auto=True)
    text = json.dumps(config)
    if raw is not None:
        text = f'{text[:-1]}, "{FIELD}": {raw}}}'
    (root / "runner.json").write_text(text)
    return text


def command(root, binary):
    return [sys.executable, SUPERVISOR, "--root", root, "--binary", binary, "run"]


def run_until(root, binary, event):
    proc = subprocess.Popen(command(root, binary), stdout=subprocess.PIPE, text=True)
    try:
        assert event.wait(60), ("upload did not reach the expected state", proc.poll())
        proc.terminate()
        out, _ = proc.communicate(timeout=15)
        assert proc.returncode == 0
        return json.loads(out)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def workspace(folder, hub):
    root = Path(folder)
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    hub.root = root
    Thread(target=hub.serve_forever, daemon=True).start()
    return root


def check_delivery(root, hub):
    """Every accepted row arrived once, in order, from one provider launch."""
    rows = [row for key, raw in hub.stored.items() if key.startswith("events:")
            for row in json.loads(raw)["events"]]
    done = json.loads(hub.stored["complete:job"])
    assert [row["seq"] for row in rows] == list(range(1, done["last_seq"] + 1))
    assert "".join(row["payload"]["text"] for row in rows if row["kind"] == "delta") == "onetwo"
    assert done["outcome"] == "completed" and done["text"] == "onetwo"
    assert (root / "starts").read_text().count("started") == 1


def timed(folder, binary, setting, delay):
    failures = ["refuse", "lose", "refuse"]
    with Hub(dict(events=failures, complete=failures)) as hub:
        root = workspace(folder, hub)
        try:
            configure(root, hub, setting)
            summary = run_until(root, binary, hub.delivered)
        finally:
            hub.shutdown()
        assert summary["finished"] == 1 and "pending_uploads" not in summary
        gaps = []
        for kind in ("events", "complete"):
            tries = [u for u in hub.uploads if u["key"] == hub.target[kind]]
            assert [u["step"] for u in tries] == failures + ["accept"], (kind, setting)
            assert len({(u["key"], u["raw"]) for u in tries}) == 1, "a retry changed its key or bytes"
            gaps += [b["arrived"] - a["answered"] for a, b in zip(tries, tries[1:])]
        # The runner reads its clock once per loop, slightly before it sees the
        # answer. A busy worker can only lengthen a gap, so bound the shortest.
        slack = min(.25, delay / 2)
        assert min(gaps) >= delay - slack, (setting, gaps)
        assert min(gaps) < delay + .7, (setting, gaps)
        assert len({u["key"] for u in hub.uploads if u["kind"] == "events"}) >= 2, "no later rows"
        first, second = hub.starts
        start_gap = second[0] - hub.refused_start_at
        assert start_gap >= .95, ("start retry delay moved", start_gap, second[0] - first[0])
        assert first[1:] == second[1:], "start retry changed"
        check_delivery(root, hub)
    print(f"{FIELD}={setting or 'absent'}: shortest retry {min(gaps):.3f}s, exact keys and bytes", flush=True)


def invalid(folder, binary):
    with Hub(dict(events=[], complete=[])) as hub:
        root = workspace(folder, hub)
        try:
            for raw in INVALID:
                refuse_setting(root, binary, hub, raw)
            assert not hub.calls and not (root / "starts").exists()
        finally:
            hub.shutdown()
    print(f"{len(INVALID)} invalid settings refused before any request", flush=True)


def refuse_setting(root, binary, hub, raw):
    text = configure(root, hub, raw)
    result = subprocess.run(command(root, binary), capture_output=True, text=True, timeout=15)
    assert result.returncode == 1, (raw, result.returncode)
    assert f"{FIELD} must be a whole number from 50 to 60000" in result.stderr, (raw, result.stderr)
    assert (root / "runner.json").read_text() == text, "a refused config was rewritten"


def restarted(folder, binary):
    """A long delay neither blocks shutdown nor survives in the saved request."""
    with Hub(dict(events=[], complete=["refuse"])) as hub:
        root = workspace(folder, hub)
        try:
            configure(root, hub, "60000")
            summary = run_until(root, binary, hub.refused)
            assert summary["pending_uploads"] == 1 and summary["finished"] == 0
            journal = root / "state-retry/job.outbox"
            saved, seen = journal.read_bytes(), len(hub.uploads)
            refuse_setting(root, binary, hub, "0")
            assert journal.read_bytes() == saved and len(hub.uploads) == seen
            configure(root, hub)
            summary = run_until(root, binary, hub.delivered)
            assert summary["finished"] == 1
        finally:
            hub.shutdown()
        tries = [u for u in hub.uploads if u["kind"] == "complete"]
        assert [u["step"] for u in tries] == ["refuse", "accept"]
        assert tries[0]["key"] == tries[1]["key"] == "complete:job"
        assert tries[0]["raw"] == tries[1]["raw"]
        check_delivery(root, hub)
    print("A saved completion kept its key and bytes across a changed setting", flush=True)


def main():
    binary = Path(sys.argv[1]).resolve()
    cases = [(timed, None, 1.0), (timed, "200", .2), (timed, "2500", 2.5), (invalid,), (restarted,)]
    for case, *args in cases:
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
            case(folder, binary, *args)


if __name__ == "__main__":
    main()
