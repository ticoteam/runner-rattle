"""One Linux process barrier per sample. This is separate from upload pacing."""
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
from time import monotonic, sleep

assert __debug__ and os.getenv("GITHUB_ACTIONS") == "true" and sys.platform == "linux"
binary = Path(sys.argv[1]).resolve()
size, iteration = map(int, sys.argv[2:4])
assert sys.argv[4:] in ([], ["stream"], ["paced"])
prefix = sys.argv[4] if len(sys.argv) == 5 else "overlap"
streaming = prefix != "overlap"
assert size in (1, 10, 30)
Path("measurements").mkdir(exist_ok=True)
ids = [f"pi-{i:02d}" for i in range(size)]
fixture = r'''
import json, os, re, sys, time
from pathlib import Path
home = Path(os.environ["HOME"])
thread = sys.argv[sys.argv.index("--session-id")+1]
def emit(**data):
    print(json.dumps(data), flush=True)
for line in sys.stdin:
    row = json.loads(line)
    if row["type"] != "prompt":
        continue
    aid = re.search(r"barrier=(pi-\d\d)", row["message"])[1]
    emit(type="session", id=thread)
    with (home / ("ready-" + aid)).open("x") as f:
        print(os.getpid(), os.getppid(), thread, file=f)
    while not (home/"release").exists():
        time.sleep(.01)
    if streaming:
        tag = "p" if paced else ""
        pieces = [f"{tag}{aid[-2:]}:{i:04d}." for i in range(2000)]
        max_late, overdue = 0, 0
        start = time.monotonic_ns()
        for i, piece in enumerate(pieces):
            if paced:
                deadline = start + i * 10_000_000
                while (remaining := deadline - time.monotonic_ns()) > 0:
                    time.sleep(remaining / 1e9)
                max_late = max(max_late, -remaining)
                overdue += -remaining >= 10_000_000
            emit(type="message_update", assistantMessageEvent=dict(type="text_delta", delta=piece))
        ended = time.monotonic_ns()
        temp = home / ("writing-" + aid)
        temp.write_text(json.dumps([start, ended, max_late, overdue]))
        temp.rename(home / ("emitted-" + aid))
        while not (home/"settle").exists():
            time.sleep(.01)
        emit(type="message_end", message=dict(role="assistant", content="".join(pieces)))
        emit(type="agent_settled")
        continue
    emit(type="message_update", assistantMessageEvent=dict(type="text_delta", delta=aid))
    emit(type="message_end", message=dict(role="assistant", content=aid))
    emit(type="agent_settled")
'''


class Server(ThreadingHTTPServer):
    request_queue_size = 128


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer([])

    def do_POST(self):
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with self.server.guard:
                self.answer(self.apply(self.server, data))
        except Exception as error:
            self.server.failure = error
            self.server.done.set()
            self.close_connection = True

    def apply(self, h, data):
        key = self.headers["Idempotency-Key"]
        path = self.path.removeprefix("/api/v2/")
        if path == "runners/heartbeat":
            assert data["capacity"] == size
            return dict(turns_at_once=size, start_places=True)
        if path == "jobs/claim":
            assert data["start_places"]
            if key not in h.claims:
                h.claims[key] = len(h.claims)
            n = h.claims[key]
            if n >= size:
                return dict(attempt=None)
            return dict(attempt=dict(id=ids[n], bot=f"bot{n}", lane="main",
                        message=dict(from_actor="human:test", body="barrier="+ids[n], id=ids[n]),
                        config=dict(runtime="pi"), start_reserved=True, start_reservation_seconds=180,
                        lease_seconds=120))
        _, aid, action = path.split("/")
        assert aid in ids
        if action == "start-place":
            assert data == {} and aid not in h.starts
            h.asks[aid] += 1
            return dict(reserved=True)
        if action == "started":
            assert key == "started:"+aid and aid not in h.starts and data["thread_id"]
            assert h.asks[aid] == 2 and "harness_allocated" not in data
            h.starts[aid] = data["thread_id"]
            return {}
        if action == "renew":
            return dict(lease_seconds=120)
        if action in ("inputs", "goal"):
            return {}
        events = h.events[aid]
        if action == "events":
            batch = data["events"]
            assert key == f"events:{aid}:{batch[0]['seq']}:{batch[-1]['seq']}"
            if streaming and any(row["kind"] == "delta" for row in batch):
                h.stream.uploads[aid] += 1
            for row in batch:
                assert row["seq"] == len(events)+1
                events.append(row)
                if streaming:
                    h.stream.observe(aid, row)
            return dict(ack_seq=len(events), historical=False)
        assert action == "complete" and key == "complete:"+aid and aid not in h.finished
        assert data["outcome"] == "completed" and data["last_seq"] == len(events)
        if streaming:
            h.stream.check(aid, events, data["text"])
        else:
            assert len(events) == 5 and data["text"] == aid
            assert [r["kind"] for r in events] == ["status","delta","message","message","status"]
            assert [r["payload"]["text"] for r in events[1:4]] == [aid]*3
        h.finished.add(aid)
        if len(h.finished) == size:
            h.done.set()
        return {}


def children(parent):
    return set(map(int, Path(f"/proc/{parent}/task/{parent}/children").read_text().split()))


def memory(pid):
    text = Path(f"/proc/{pid}/smaps_rollup").read_text()
    row = {k.lower()+"_kib": int(v) for k, v in re.findall(r"^(Rss|Pss):\s+(\d+) kB$", text, re.M)}
    # Fields 14 and 15 are process CPU ticks, excluding child time.
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    hz = os.sysconf("SC_CLK_TCK")
    row.update(user_to_barrier_s=int(stat[11])/hz, system_to_barrier_s=int(stat[12])/hz)
    return row


def sample(h, home, parent):
    assert set(h.starts) == set(ids) and not h.finished
    processes, reapers = set(), set()
    for aid in ids:
        process, reaper, thread = (home / ("ready-"+aid)).read_text().split()
        assert thread == h.starts[aid]
        processes.add(int(process))
        reapers.add(int(reaper))
        assert children(int(reaper)) == {int(process)}
    assert len(processes) == len(reapers) == size
    runner, = children(parent) - reapers
    assert Path(f"/proc/{runner}/exe").samefile(binary)
    groups = dict(runner=[runner], providers=sorted(processes), reapers=sorted(reapers),
                  supervisor=[parent], hub=[os.getpid()])
    if streaming:
        if hasattr(h, "initial_groups"):
            assert h.initial_groups == groups
        else:
            h.initial_groups = groups
    began = monotonic()
    result = {}
    for label, pids in groups.items():
        rows = [memory(pid) for pid in pids]
        for key in ("rss_kib", "pss_kib", "user_to_barrier_s", "system_to_barrier_s"):
            result[label+"_"+key] = sum(row[key] for row in rows)
    result["scan_ms"] = (monotonic()-began)*1000
    assert children(parent) == reapers | {runner}
    assert set().union(*(children(r) for r in reapers)) == processes
    assert not h.finished
    return result


def exercise(home, h):
    h.done, h.guard, h.failure = Event(), Lock(), None
    if streaming:
        from stream_roles import Stream
        h.stream = Stream(ids, prefix == "paced")
    h.claims, h.asks, h.starts, h.events, h.finished = {}, defaultdict(int), {}, defaultdict(list), set()
    Thread(target=h.serve_forever, daemon=True).start()
    (home/"fake").mkdir()
    (home/"fake/pi.py").write_text(f"streaming = {streaming}\npaced = {prefix == 'paced'}\n" + fixture)
    config = dict(url=f"http://127.0.0.1:{h.server_port}", runner_id="overlap", projects_dir="bots",
                  capacity=size, start_places=True, token="synthetic")
    (home/"runner.json").write_text(json.dumps(config))
    origin = monotonic()
    proc = subprocess.Popen([sys.executable, "supervisor.py", "--root", home, "--binary", binary, "run"],
                            stdout=subprocess.PIPE, text=True)
    try:
        while not all((home/("ready-"+aid)).is_file() and (home/("ready-"+aid)).stat().st_size for aid in ids):
            if h.failure: raise h.failure
            assert proc.poll() is None and monotonic()-origin < 60, ("barrier not reached", len(h.starts), size)
            sleep(.01)
        reached = monotonic()
        with h.guard:
            result = sample(h, home, proc.pid)
        if streaming:
            h.stream.measure(home, h, proc, sample, result)
        else:
            (home/"release").touch()
        assert h.done.wait(60), (size, len(h.finished))
        if h.failure: raise h.failure
        done = monotonic()
    finally:
        (home/"release").touch()
        if streaming:
            (home/"settle").touch()
        proc.terminate()
        try:
            stdout, _ = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
    assert proc.returncode == 0 and json.loads(stdout)["finished"] == size
    if streaming:
        result.update(exit_code=proc.returncode, run=os.environ["GITHUB_RUN_ID"],
                      attempt=os.environ["GITHUB_RUN_ATTEMPT"])
    assert h.finished == set(ids) and len(set(h.starts.values())) == size
    with sqlite3.connect(f"file:{home}/state-overlap/runner.sqlite?mode=ro", uri=True) as db:
        for aid in ids:
            stored = [dict(seq=n, kind=k, payload=json.loads(v)) for n, k, v in db.execute(
                "select seq,kind,payload from events where attempt_id=? order by seq", (aid,))]
            assert stored == h.events[aid]
            assert db.execute("select ack,phase from attempts where id=?", (aid,)).fetchone() == (len(stored),"synced")
    result.update(revision=os.environ["GITHUB_SHA"], flavor=os.environ["MEASURE_FLAVOR"],
                  app_revision=os.getenv("APP_REVISION", os.environ["GITHUB_SHA"]),
                  round=iteration, turns=size, starts=len(h.starts), concurrent=size, completions=len(h.finished),
                  events=sum(map(len, h.events.values())), exact=True, provider="pi",
                  to_barrier_s=reached-origin, to_complete_s=done-origin)
    return result


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
    with Server(("127.0.0.1", 0), Hub) as server:
        try:
            record = exercise(Path(folder), server)
        finally:
            server.shutdown()
line = json.dumps(record, sort_keys=True)
Path(f"measurements/{prefix}-{size}-{iteration}.json").write_text(line + "\n")
print(prefix.upper(), line, flush=True)
