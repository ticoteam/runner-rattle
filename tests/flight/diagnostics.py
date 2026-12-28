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
import json, os, signal, sys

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
    for label, encoding in [("synthétic-old-marker", "utf-16-le"), ("synthétic-new-marker", "utf-16-be")]:
        sys.stderr.buffer.write(b"left " + label.encode(encoding) + b" right\n")
    sys.stderr.buffer.write("unlisted-é".encode("utf-16-le") + b"\n")
    print("last line", file=sys.stderr)
    sys.stderr.flush()
    # A descendant inherits stderr. The supervisor's per-child reaper
    # owns this generated process and removes it on the parent's exit.
    if os.fork() == 0:
        os.close(1)
        while True:
            signal.pause()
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
                config=dict(runtime="pi"), redact_values=[mask, mask.replace("synthetic", "synthétic")],
                lease_seconds=90)))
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
    check(tail.count("••••") == 4 and tail.count("[redacted]") >= 3, "merged masks and shapes")
    check(tail.splitlines().count("left •••• right") == 2, "wide initial and lent mask boundaries")
    check(len(tail.splitlines()) == 200 and len(tail.encode()) <= 65536, "stderr bounds")
    check([row[0] for row in failed] == [f"call-{i:02}" for i in range(4, 24)], "retention order")
    for _, data, _ in failed:
        check(all(marker not in data for marker in (OLD, NEW, SHAPE)), "unscrubbed row")
        item = json.loads(data)
        check(len(item["output_tail"].splitlines()) == 40 and len(item["output_tail"].encode()) <= 4096,
              "output bounds")
        check(990 <= len(item["command"]) <= 1000 and item["exit_code"] == 1, "command bounds")
    print("PASS diagnostic masks, isolated delivery, rolling caps, transient retry and terminal refusal")


CALLS = r'''
import json, sys


def emit(**row):
    print(json.dumps(row), flush=True)


def receive(method):
    row = json.loads(sys.stdin.readline())
    assert row["method"] == method
    # initialized is a notification. Only the requests have an ID.
    return row.get("id")


def item(turn, event, **call):
    emit(method="item/" + event, params=dict(threadId="shared", turnId=turn, item=call))


emit(id=receive("initialize"), result={})
receive("initialized")
emit(id=receive("thread/start"), result=dict(thread=dict(id="shared")))
for turn in ("earlier", "current"):
    emit(id=receive("turn/start"), result=dict(turn=dict(id=turn)))
    emit(method="turn/started", params=dict(threadId="shared", turn=dict(id=turn)))
    if turn == "earlier":
        emit(method="thread/started", params=dict(thread=dict(id="nested", parentThreadId="shared")))
        emit(method="item/started", params=dict(threadId="nested", turnId="inside", item=dict(
             type="commandExecution", id="prior-child", command="demo")))
        item(turn, "started", type="commandExecution", id="stale", command="demo")
        item(turn, "started", type="commandExecution", id="gone", processId="lost", command="demo")
    else:
        waiter = dict(type="collabAgentToolCall", id="waiter", tool="wait", receiverThreadIds=["nested"])
        item(turn, "started", **waiter)
        emit(method="item/completed", params=dict(threadId="nested", turnId="inside", item=dict(
             type="commandExecution", id="prior-child", command="demo", status="failed", exitCode=2,
             aggregatedOutput="stale-result")))
        item(turn, "completed", status="completed", **waiter)
        item("earlier", "completed", type="commandExecution", id="stale", status="failed",
             command="demo", aggregatedOutput="stale-result", exitCode=2)
        item(turn, "completed", type="commandExecution", id="good", status="completed",
             command="demo", aggregatedOutput="unused-result", exitCode=0)
        item(turn, "completed", type="commandExecution", id="ui", status="failed", exitCode=1,
             command="demo synthetic-old-marker test",
             aggregatedOutput="oldline\n" * 45 + "synthetic-new-marker\nlast-result")
        item(turn, "completed", type="dynamicToolCall", id="node", tool="node", status="failed",
             arguments=dict(code="fixture synthetic-new-marker"),
             contentItems=[dict(text="node-result")])
        item(turn, "completed", type="dynamicToolCall", id="node", tool="node", status="failed",
             arguments=dict(code="second-copy"), contentItems=[dict(text="second-copy")])
        item(turn, "completed", type="mcpToolCall", id="mcp", server="sample", tool="demo", status="failed",
             arguments=dict(path="opaque-input"), result=dict(content=[dict(text="server-result")]))
    emit(method="turn/completed", params=dict(threadId="shared", turn=dict(id=turn, status="completed")))
    if turn == "earlier":
        emit(id=receive("thread/backgroundTerminals/list"), result=dict(data=[dict(processId="retained")]))
sys.stdin.read()
'''


class Captured(Handler):
    def do_POST(self):
        hub = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        row = json.loads(raw)
        aid, action = self.path.split("/")[-2:]
        if any(x.encode() in raw for x in [OLD, NEW, "stale-result", "second-copy", "unused-result", "opaque-input"]):
            hub.leaked = True
        if action == "claim" and len(hub.done) == hub.started and hub.started < 2:
            if hub.started and not hub.kept:
                return self.reply({})
            aid, mask = [("earlier", OLD), ("current", NEW)][hub.started]
            hub.started += 1
            return self.reply(dict(attempt=dict(id=aid, bot="demo", prompt=aid, thread_id="shared", lease_seconds=60,
                             config=dict(runtime="codex"), redact_values=[mask])))
        if action == "heartbeat":
            if row.get("kept_sessions") == ["earlier"]:
                hub.kept = True
            return self.reply(dict(turns_at_once=1, run_diagnostics=True))
        if action == "events":
            hub.interrupted.extend((aid, e["payload"]["item_id"]) for e in row["events"]
                                   if e["kind"] == "tool" and e["payload"].get("status") == "interrupted")
            for e in row["events"]:
                payload = e["payload"]
                if e["kind"] == "tool" and payload.get("item_id") == "prior-child":
                    hub.owned.append((aid, payload.get("turn_id"), payload.get("parent_id"), payload["status"]))
            if any(x in raw for x in (b"output_tail", b"command", b"-result", b"oldline")):
                hub.leaked = True
            return self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        if action == "diagnostics":
            if aid != "current":
                hub.leaked = True
            hub.tools.extend(row.get("failed_tools", []))
        if action == "complete":
            hub.done[aid] = row
        self.reply({})
        if any(item["outcome"] != "completed" for item in hub.done.values()) or (
                len(hub.done) == 2 and len(hub.tools) >= 3):
            hub.finished.set()


def calls(root, binary, hub):
    hub.kept, hub.interrupted, hub.owned = False, [], []
    (root / "fake").mkdir()
    (root / "fake/codex.py").write_text(CALLS)
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="calls", keep_warm=True,
                  features=dict(run_diagnostics=True), capacity=1)
    (root / "runner.json").write_text(json.dumps(config))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        check(hub.finished.wait(30), f"missing calls jobs={len(hub.done)} calls={len(hub.tools)}")
        check(all(row["outcome"] == "completed" for row in hub.done.values()), "warm continuation")
        check(hub.kept and hub.interrupted == [("earlier", "gone")], "terminal owner and lost command")
        check(hub.owned == [("earlier", "earlier", "nested", "started")], "child attribution on a later wait")
        check(not hub.leaked, "stale, repeated or private result")
        rows = {item["item_id"]: item for item in hub.tools}
        check(len(hub.tools) == 3 and set(rows) == {"ui", "node", "mcp"}, "accepted failures only")
        shell = rows["ui"]
        check(shell["tool"] == "shell" and shell["exit_code"] == 1 and "••••" in shell["command"], "shell fields")
        check(len(shell["output_tail"].splitlines()) == 40 and shell["output_tail"].endswith("last-result"),
              "shell tail")
        check("••••" in rows["node"]["command"] and rows["node"]["output_tail"] == "node-result", "dynamic result")
        check(rows["mcp"]["command"] == "" and rows["mcp"]["output_tail"] == "server-result", "nested output")
        print("PASS Codex diagnostics exclude earlier turns, repeated frames and successful calls")
    finally:
        child.terminate()
        check(child.wait(timeout=10) == 0, "calls shutdown")


LEASE_CLI = r'''
import fcntl, json, os, signal, sys
from pathlib import Path

folder = Path(__file__).parent
labels = Path(os.environ["TICO_LEASE_FILE"])

def emit(**frame):
    print(json.dumps(frame), flush=True)

def read(method):
    frame = json.loads(sys.stdin.readline())
    assert frame["method"] == method
    return frame.get("id")

def record():
    print("observed " + labels.read_text(), file=sys.stderr, flush=True)

if Path(__file__).stem == "claude":
    for index in (1, 2):
        request = json.loads(sys.stdin.readline())
        assert request["type"] == "user"
        emit(type="system", subtype="init", session_id="retained")
        emit(type="user", isReplay=True, uuid=request["uuid"])
        record()
        if index == 1:
            emit(type="result", result="done")
else:
    emit(id=read("initialize"), result={})
    read("initialized")
    emit(id=read("thread/start"), result=dict(thread=dict(id="retained")))
    for turn in ("a", "b"):
        emit(id=read("turn/start"), result=dict(turn=dict(id=turn)))
        emit(method="turn/started", params=dict(threadId="retained", turn=dict(id=turn)))
        record()
        if turn == "a":
            emit(method="turn/completed", params=dict(threadId="retained", turn=dict(id=turn, status="completed")))
# The generated helper inherits stdout, stderr and the lock. No PID is
# supplied by the hub or looked up outside the private fixture.
held = (folder / "held").open("w")
fcntl.flock(held, fcntl.LOCK_EX)
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True:
        signal.pause()
sys.exit(7)
'''


class Labels(Handler):
    def do_POST(self):
        hub = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if any(name in raw for name in (b"fixture-first", b"fixture-second")):
            hub.leaked = True
        body = json.loads(raw)
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and len(hub.done) == hub.started and hub.started < 2:
            name = ("first", "second")[hub.started]
            hub.started += 1
            return self.reply(dict(attempt=dict(id=name, bot="demo", prompt=name, thread_id="retained",
                config=dict(runtime=hub.runtime), synthetic_lease=True, run_timings=True,
                run_timings_turn=True, lease_seconds=60)))
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1, run_diagnostics=True))
        if op == "events":
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "complete":
            hub.done[aid] = body
        if op == "diagnostics" and "tail" in body:
            hub.tails.append((aid, body["tail"]))
        self.reply({})
        if len(hub.done) == 2 and hub.tails:
            hub.finished.set()


def leased(root, binary, hub):
    import fcntl
    (root / "fake").mkdir()
    (root / "fake" / (hub.runtime + ".py")).write_text(LEASE_CLI)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="mask", projects_dir="projects",
               token="synthetic", keep_warm=True, capacity=1, features=dict(run_diagnostics=True))
    (root / "runner.json").write_text(json.dumps(cfg))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        check(hub.finished.wait(25), f"held output {hub.runtime} jobs={len(hub.done)} tails={len(hub.tails)}")
        with (root / "fake/held").open("r") as released:
            fcntl.flock(released, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(not hub.leaked, "fixture label in an outbound request")
        check(hub.tails == [("second", "observed ••••\nobserved ••••")], "both issued labels scrubbed")
        check(hub.done["first"]["outcome"] == "completed", "first process turn")
        check(hub.done["second"]["outcome"] == "failed" and hub.done["second"]["timings"]["warm"],
              "retained child failed without replay")
        print("PASS retained", hub.runtime, "labels scrubbed on exit, inherited pipes closed")
    finally:
        child.terminate()
        check(child.wait(timeout=10) == 0, "masking shutdown")


if __name__ == "__main__":
    for handler, test, runtime in ((Handler, run, "pi"), (Captured, calls, "codex"),
                                   (Labels, leased, "claude"), (Labels, leased, "codex")):
        with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), handler) as hub:
            hub.runtime = runtime
            hub.started, hub.tools, hub.tails, hub.done = 0, [], [], {}
            hub.finished, hub.leaked = Event(), False
            Thread(target=hub.serve_forever, daemon=True).start()
            try:
                test(Path(tmp), Path(sys.argv[1]).resolve(), hub)
            finally:
                hub.shutdown()
