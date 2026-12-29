"""Measure a single synthetic runner and a real loopback writer in separate processes."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
import time
from resources import metrics

assert __debug__ and os.environ["GITHUB_ACTIONS"] == "true"


def fixtures():
    def row(kind, **payload):
        rows.append(dict(seq=len(rows) + 1, kind=kind, payload=payload))
    rows = []
    row("status", waiting="")
    for i in range(2000):
        if i and i % 400 == 0:
            for phase in ("started", "completed"):
                row("tool", name="shell", item_id=f"call_{i}", phase=phase)
        row("delta", text=f"Acme renewal line {i:05} is on track. ")
    row("message", text="Acme's renewal summary is ready.", final=True)
    row("tokens", input=1200, output=3400)
    row("status", done=True)
    assert len(rows) == 2012
    return rows


class Hub(ThreadingHTTPServer):
    request_queue_size = 128

    def __init__(self, turns):
        super().__init__(("127.0.0.1", 0), Handler)
        self.writer = Lock()
        self.arrivals = {f"a-bench-{i:02}": [] for i in range(turns)}
        self.events = {aid: [] for aid in self.arrivals}
        self.post_us, self.poll_us, self.errors = [], [], []
        self.beats, self.claims = 0, 0
        self.started = Event()

    def handle_error(self, request, client_address):
        self.errors.append(type(sys.exception()).__name__)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_result(self, obj):
        payload = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        assert self.path == "/api/v2/runners/assignments"
        self.send_result([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        arrived = time.time_ns() // 1000
        start = time.perf_counter_ns()
        hub = self.server
        if self.path == "/api/v2/runners/heartbeat":
            hub.beats += 1
            return self.send_result({})
        if self.path == "/api/v2/jobs/claim":
            hub.claims += 1
            hub.started.set()
            return self.send_result({})
        _, api, version, category, aid, op = self.path.split("/")
        assert (api, version, category) == ("api", "v2", "attempts") and aid in hub.events
        # Timestamp arrival after parsing, before waiting for the shared writer.
        with hub.writer:
            if op == "events":
                rows = body["events"]
                assert 0 < len(rows) <= 100
                lo = len(hub.events[aid]) + 1
                hi = lo + len(rows) - 1
                assert self.headers["Idempotency-Key"] == f"events:{aid}:{lo}:{hi}"
                time.sleep(.003 + .000015 * len(rows))
                hub.events[aid].extend(rows)
                hub.arrivals[aid].extend([arrived] * len(rows))
                hub.post_us.append((time.perf_counter_ns() - start) / 1000)
                response = {"ack_seq": hi}
            else:
                assert op == "inputs" and body == {}
                time.sleep(.0015)
                hub.poll_us.append((time.perf_counter_ns() - start) / 1000)
                response = {}
        self.send_result(response)


def rank(values, p=95):
    return sorted(values)[(len(values) * p + 99) // 100 - 1]


def verify(root, hub, row, size):
    expected = fixtures()
    times = [json.loads(line) for line in (root / "timing.ndjson").read_text().splitlines()]
    assert len(times) == size and row["turns"] == size and row["rows"] == 2012 * size
    assert row["clock_us"] >= 20_090_000 + (size - 1) * 7000
    assert row["uploads"] == len(hub.post_us) and row["polls"] == len(hub.poll_us)
    assert set(item["id"] for item in times) == set(hub.events)
    sample = {"first": [1], "control": [i for i, v in enumerate(expected)
                                      if i > 0 and v["kind"] not in ("delta", "tokens")]}
    assert len(sample["control"]) == 10
    latencies = {}
    anchor = min(item["emitted"][0] for item in times)
    for lane in times:
        aid = lane["id"]
        assert hub.events[aid] == expected, f"hub content mismatch on {aid}"
        start = anchor + int(aid[-2:]) * 7000
        assert lane["emitted"] == [start + min(i, 2009) * 10000 for i in range(2012)]
        for emitted, generated, committed, arrived in zip(
                lane["emitted"], lane["generated"], lane["committed"], hub.arrivals[aid], strict=True):
            assert emitted <= generated <= committed <= arrived, "invalid timestamp ordering"
        for name, indices in sample.items():
            for origin in ("emitted", "generated", "committed"):
                values = latencies.setdefault(f"{name}_{origin}", [])
                values.extend(hub.arrivals[aid][i] - lane[origin][i] for i in indices)
    for key, values in latencies.items():
        row[key + "_p50_us"] = rank(values, 50)
        row[key + "_p95_us"] = rank(values)
        row[key + "_samples"] = len(values)
        row[key + "_raw_us"] = values
    row.update(uploads_per_turn=row["uploads"] / size, rows_per_s=1e6 * row["rows"] / row["clock_us"],
               writer_p95_us=rank(hub.post_us), poll_writer_p95_us=rank(hub.poll_us),
               deltas=size * 2000, exact_hub_equality=True, checked_at_rest=True)


def measure(root, binary, hub, size, policy, round_number):
    url = f"http://127.0.0.1:{hub.server_port}"
    command = [sys.executable, Path(__file__).with_name("adapter.py"),
               "--root", root, "--binary", binary]
    if size:
        command += ["--delivery", "http", str(size), policy, url]
    else:
        cfg = dict(runner_id="idle", url=url, token="synthetic", projects_dir="projects")
        (root / "runner.json").write_text(json.dumps(cfg))
        command += ["run"]
    Thread(target=hub.serve_forever, daemon=True).start()
    started = time.perf_counter_ns()
    child = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
    try:
        if not size:
            assert hub.started.wait(15)
            time.sleep(60)
            child.terminate()
        output, _ = child.communicate()
        duration = (time.perf_counter_ns() - started) / 1e9
        hub_cost = metrics(resource.getrusage(resource.RUSAGE_SELF), duration)
        assert child.returncode == 0 and not hub.errors, (child.returncode, hub.errors[:3])
        row = json.loads(output)
        if size:
            verify(root, hub, row, size)
        else:
            assert hub.beats and hub.claims and row["finished"] == 0
            row.update(mode="idle", turns=0, policy=policy, idle_s=60, beats=hub.beats, claims=hub.claims)
        cost = json.loads((root / "actors.json").read_text())
        assert cost["exit_code"] == 0 and cost["sqlite_calls"] > 0
        row.update(**cost, hub=hub_cost, round=round_number, duration_s=duration,
                   revision=os.environ["GITHUB_SHA"], run=os.environ["GITHUB_RUN_ID"],
                   app_revision=os.getenv("APP_REVISION", os.environ["GITHUB_SHA"]),
                   flavor=os.environ["MEASURE_FLAVOR"])
        row["total_cpu_s"] = sum(row[actor]["cpu_s"] for actor in ("hub", "runner", "adapter"))
        row["total_average_cores"] = row["total_cpu_s"] / duration
        output_dir = Path("measurements")
        output_dir.mkdir(exist_ok=True)
        (output_dir / f"elapsed-{size}-{policy}-{round_number}.json").write_text(json.dumps(row) + "\n")
        print(json.dumps({k: v for k, v in row.items() if not k.endswith("_raw_us")}, sort_keys=True))
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        hub.shutdown()


if __name__ == "__main__":
    size = int(sys.argv[2])
    assert size in (0, 1, 10, 30)
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp:
        with Hub(size) as server:
            measure(Path(temp), Path(sys.argv[1]).resolve(), server, size, sys.argv[3], int(sys.argv[4]))
