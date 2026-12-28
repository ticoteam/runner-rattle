"""Disposable, synthetic stderr and failed-call storage. Never log a captured line."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

ROOT = Path(__file__).resolve().parents[2]
OLD = "synthetic-old-marker"
NEW = "synthetic-new-marker"
SHAPE = "fixture-shape"
FIXTURE = r'''
import json, sys

def say(**data):
    print(json.dumps(data), flush=True)

count = 0
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "prompt":
        continue
    count += 1
    if count == 1:
        assert req["message"] == "before"
        say(type="session", id="stored")
        say(type="agent_settled")
        continue
    assert req["message"] == "after"
    for i in range(24):
        key = f"call-{i:02}"
        say(type="tool_execution_start", toolCallId=key, toolName="bash",
            args=dict(command="demo synthetic-old-marker " + "x " * 700))
        output = "oldline\n" * 60 + "synthetic-new-marker\npassword=fixture-shape\nfinal"
        result = dict(exitCode=1, content=[dict(type="text", text=output)])
        say(type="tool_execution_end", toolCallId=key, toolName="bash", isError=(i != 0), result=result)
    print("oldline\n" * 250, file=sys.stderr)
    print("é" * 5000, file=sys.stderr)
    print("before synthetic-old-marker and synthetic-new-marker", file=sys.stderr)
    print("Bearer fixture-shape", file=sys.stderr)
    print("source /tmp/private-synthetic", file=sys.stderr)
    sys.stderr.flush()
    sys.stderr.buffer.write("synthétic-new-marker".encode("utf-16-le") + b"\n")
    print("last line", file=sys.stderr)
    sys.exit(7)
'''


def check(value, label):
    if not value:
        raise AssertionError(label)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        wire = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        hub = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if any(x.encode() in raw for x in [OLD, NEW, SHAPE, "private-synthetic"]):
            hub.leaked = True
        body = json.loads(raw)
        path = self.path.removeprefix("/api/v2/")
        if path == "jobs/claim":
            if len(hub.done) >= 2 or len(hub.done) != hub.started:
                self.reply({})
                return
            aid, mask = ("before", OLD) if hub.started == 0 else ("after", NEW)
            hub.started += 1
            self.reply(dict(attempt=dict(id=aid, thread_id="stored", prompt=aid, bot="diagnostics",
                config=dict(runtime="pi"), redact_values=[mask], lease_seconds=90)))
        elif path.endswith("/events"):
            if b"failed_tool" in raw or b"stderr_tail" in raw or b"oldline" in raw:
                hub.leaked = True
            self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        elif path.endswith("/complete"):
            hub.done[path.split("/")[1]] = body
            self.reply({})
        elif path.endswith("/diagnostics"):
            if "tail" in body:
                hub.tails.append(body["tail"])
                self.reply({}, 503 if len(hub.tails) == 1 else 200)
            else:
                hub.tools.extend(body["failed_tools"])
                self.reply({}, 404)
        elif path.endswith("/heartbeat"):
            self.reply(dict(turns_at_once=1, run_diagnostics=True))
        else:
            self.reply({})
        if len(hub.done) == 2 and len(hub.tails) >= 2 and hub.tools:
            hub.finished.set()


def run(root, binary, hub):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(FIXTURE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="diag", projects_dir="projects",
               token="synthetic", keep_warm=True, capacity=1, features=dict(run_diagnostics=True))
    (root / "runner.json").write_text(json.dumps(cfg))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        check(hub.finished.wait(40), f"diagnostic queue stalled jobs={len(hub.done)} tails={len(hub.tails)} tools={len(hub.tools)}")
        with closing(sqlite3.connect(root / "state-diag/runner.sqlite")) as db:
            deadline = time.monotonic() + 5
            while True:
                status = db.execute("SELECT revision,uploaded FROM attempt_stderr").fetchall()
                failed = db.execute("SELECT item_id,detail,uploaded FROM attempt_failed_tools ORDER BY rowid").fetchall()
                if status == [(1, 1)] and len(failed) == 20 and all(uploaded for _, _, uploaded in failed):
                    break
                check(time.monotonic() < deadline, "diagnostic receipt state")
                time.sleep(0.05)
        child.terminate()
        child.wait(timeout=10)
        check(child.returncode == 0, "diagnostic shutdown")
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    check(not hub.leaked, "unmasked diagnostic data")
    telemetry = (root / "state-diag/flight.ndjson").read_text()
    check(not any(s in telemetry for s in [OLD, NEW, SHAPE, "private-synthetic", str(root)]),
          "private material in flight record")
    records = [json.loads(line) for line in telemetry.splitlines()]
    check(records[0]["kind"] == "runner.start" and records[-1]["kind"] == "runner.process",
          "writer shutdown did not flush")
    sample = records[-1]
    check(sample["turns"] == 0 and sample["dropped"] == 0 and sample["rss_bytes"] > 0
          and min(sample[key] for key in ("cpu_user_ms", "cpu_system_ms", "children_cpu_ms")) >= 0,
          "process counters")
    check([(r["attempt"], r["bot"], r["runtime"], r["outcome"]) for r in records
           if r["kind"] == "runner.turn"] == [
               ("before", "diagnostics", "pi", "completed"), ("after", "diagnostics", "pi", "failed")],
          "turn metadata")
    check(hub.done["before"]["outcome"] == "completed", "first process turn")
    check("error" not in hub.done["after"], "private error on completion wire")
    journal = root / "state-diag/after.outbox"
    local, = [row["data"] for row in map(json.loads, journal.read_text().splitlines()) if row["op"] == "completion"]
    check(local["error"] == "Process exited (exit code 7)", "opaque exit reason")
    check(len(hub.tails) == 2 and hub.tails[0] == hub.tails[1], "retry changed snapshot")
    tail = hub.tails[-1]
    check(tail.endswith("last line") and "[oversized stderr line omitted]" in tail, "oversize handling")
    check(tail.count("••••") == 2 and tail.count("[redacted]") >= 3, "merged masks and shapes")
    check(len(tail.splitlines()) == 200 and len(tail.encode()) <= 65536, "stderr bounds")
    check([row[0] for row in failed] == [f"call-{i:02}" for i in range(4, 24)], "retention order")
    for _, data, _ in failed:
        check(all(marker not in data for marker in (OLD, NEW, SHAPE)), "unscrubbed row")
        item = json.loads(data)
        check(len(item["output_tail"].splitlines()) == 40 and len(item["output_tail"].encode()) <= 4096,
              "output bounds")
        check(990 <= len(item["command"]) <= 1000 and item["exit_code"] == 1, "command bounds")
    print("PASS diagnostic masks, isolated delivery, rolling caps, transient retry and terminal refusal")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.started, hub.tools, hub.tails, hub.done = 0, [], [], {}
        hub.finished, hub.leaked = Event(), False
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
