"""Stop a finished Claude turn at the edges of its handoff to the next turn.

Each stop arrives while the runner waits for one supervisor reply. The second
stopped renewal proves that the first is already queued inside the runner, so
no case depends on a sleep. Uses a loopback hub and a generated Claude only.
"""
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

THREAD = "fixture-kept"
# keep: no stop. The warm process must serve both turns, or the rest prove nothing.
# sweep: stopped during the quiet check, before the runner decides to keep it.
# finish: stopped after that decision, before the attempt is recorded as over.
# restart: a refused compaction replaces the process, whose exit arrives late.
# restart-stop: stopped as that exit arrives, before a replacement starts.
CASES = ("keep", "sweep", "finish", "restart", "restart-stop")


class State:
    def __init__(self, case):
        self.case = case
        self.restarts = case.startswith("restart")
        self.deadline = time.monotonic() + 30
        self.claimed, self.outcomes = [], {}
        # Spawns, exits and prompts in the order the supervisor handled them.
        self.log = []
        self.target, self.stops, self.queued = "", 0, threading.Event()
        self.quiet = self.fired = False
        self.held, self.renewed, self.released = None, 0, False
        self.finished = threading.Event()

    def stop(self, aid):
        """Return only once a stop for this attempt is waiting in the runner."""
        assert not self.fired
        self.fired = True
        self.target = aid
        assert self.queued.wait(10), "the stopped renewal was not delivered"

    def spawns(self):
        return [row for row in self.log if row[0] == "spawn"]

    def prompts(self):
        return [row for row in self.log if row[0] == "prompt"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value):
        content = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "claim":
            if len(state.claimed) == 2 or (state.claimed and "first" not in state.outcomes):
                return self.reply({})
            name = "second" if state.claimed else "first"
            state.claimed.append(name)
            attempt = dict(id=name, bot="fixture", prompt=name, thread_id=THREAD,
                           config=dict(runtime="claude"), lease_seconds=60)
            if name == "second" and state.restarts:
                attempt["compact_first"] = True
            return self.reply(dict(attempt=attempt))
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if op == "renew":
            if aid == "second" and state.held:
                state.renewed += 1
            if aid != state.target:
                return self.reply(dict(lease_seconds=60))
            # The runner asks again only after it has queued the last answer.
            state.stops += 1
            if state.stops == 2:
                state.queued.set()
            return self.reply(dict(stop=True, lease_seconds=60))
        if op == "events":
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "inputs":
            return self.reply(dict(messages=[]))
        if op == "complete":
            state.outcomes[aid] = data["outcome"]
            self.reply({})
            if len(state.outcomes) == 2:
                state.finished.set()
            return
        self.reply({})


class Racing(supervisor.Processes):
    def action(self, req):
        assert time.monotonic() < state.deadline, (state.case, state.claimed, state.outcomes, state.log)
        op, key = req["op"], req.get("id", "")
        if state.finished.is_set():
            self.stopping = True
        if state.case == "finish" and state.quiet and not state.fired:
            # Saving the session comes between the quiet check and the final
            # lifecycle event. A poll here would mean the window was missed.
            assert op != "poll", "no supervisor request before the turn was recorded as over"
            state.stop("first")
        if op == "spawn" and key.startswith("turn-"):
            state.log.append(("spawn", key, req["args"]))
        if op == "out" and key.startswith("turn-"):
            frame = json.loads(req["encoded"]) if "encoded" in req else req["frame"]
            if frame["type"] == "user":
                state.log.append(("prompt", key, frame["message"]["content"][0]["text"]))
        answer = super().action(req)
        if op == "fixture_claude_quiet" and key == "turn-first" and "second" not in state.claimed:
            assert answer["quiet"], "the generated Claude should be reusable"
            state.quiet = True
            if state.case == "sweep" and not state.fired:
                state.stop("first")
        if op == "poll":
            self.exits(answer)
        return answer

    def exits(self, answer):
        for item in answer["events"].copy():
            if item["op"] != "exit" or not item["id"].startswith("turn-"):
                continue
            if state.case == "restart" and not state.released and not state.finished.is_set():
                state.held = item
                answer["events"].remove(item)
                continue
            if state.case == "restart-stop" and not state.fired and not state.finished.is_set():
                state.stop("second")
            state.log.append(("exit", item["id"]))
        if state.held:
            if state.renewed >= 2:
                answer["events"].append(state.held)
                state.log.append(("exit", state.held["id"]))
                state.held, state.released = None, True
            else:
                answer["live"] += 1


CLAUDE = """
import json, sys
flag = "--resume" if "--resume" in sys.argv else "--session-id"
session = sys.argv[sys.argv.index(flag) + 1]
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "user":
        continue
    compact = req["message"]["content"][0]["text"] == "/compact"
    print(json.dumps(dict(type="system", subtype="init", session_id=session)))
    print(json.dumps(dict(type="user", isReplay=True, uuid=req["uuid"], session_id=session)))
    if compact:
        result = dict(type="result", subtype="error", is_error=True, result="synthetic compaction refused")
    else:
        result = dict(type="result", subtype="success", result="done")
    print(json.dumps(result), flush=True)
"""


def option(args, name):
    return args[args.index(name) + 1] if name in args else None


def check():
    case, spawns, prompts = state.case, state.spawns(), state.prompts()
    seen = (case, state.outcomes, state.log)
    assert spawns[0][1] == "turn-first" and option(spawns[0][2], "--session-id") == THREAD, seen
    assert prompts[0][1] == "turn-first" and prompts[0][2].endswith("first"), seen
    assert state.fired == (case in ("sweep", "finish", "restart-stop")), seen
    if case == "keep":
        assert len(spawns) == 1 and [row[1] for row in prompts] == ["turn-first"] * 2, seen
        assert state.outcomes == dict(first="completed", second="completed"), seen
    elif case in ("sweep", "finish"):
        # The stopped process takes nothing more, and is gone before the same
        # thread starts another. The saved session itself is still good.
        assert [row[1] for row in spawns] == ["turn-first", "turn-second"], seen
        assert [row[1] for row in prompts] == ["turn-first", "turn-second"], seen
        assert state.log.index(("exit", "turn-first")) < state.log.index(spawns[1]), seen
        assert option(spawns[1][2], "--resume") == THREAD, seen
        assert state.outcomes["first"] == "interrupted", seen
        assert state.outcomes["second"] == "completed", seen
    else:
        assert prompts[1][1:] == ("turn-first", "/compact"), seen
        if case == "restart-stop":
            assert len(spawns) == 1 and len(prompts) == 2, seen
            assert state.outcomes == dict(first="completed", second="interrupted"), seen
            return
        assert state.released and len(spawns) == 2 and len(prompts) == 3, seen
        gone = next(i for i, row in enumerate(state.log) if row[0] == "exit")
        assert gone < state.log.index(spawns[1]) < state.log.index(prompts[2]), seen
        # A new session, whose first prompt carries the handoff.
        assert "--resume" not in spawns[1][2], seen
        assert option(spawns[1][2], "--session-id") not in (None, THREAD), seen
        assert "New session: your previous session here could not be compacted" in prompts[2][2], seen
        assert prompts[2][2].endswith("second"), seen
        assert state.outcomes == dict(first="completed", second="completed"), seen


supervisor.Processes = Racing
binary = str(Path(sys.argv[1]).resolve())
failed = []
for name in CASES:
    state = State(name)
    with tempfile.TemporaryDirectory(prefix="runner-rattle-race-", dir="/tmp") as tmp:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        with HTTPServer(("127.0.0.1", 0), Handler) as hub:
            config = dict(runner_id="demo", projects_dir="projects", synthetic_renew_ms=75, capacity=1,
                          keep_warm=True, url=f"http://127.0.0.1:{hub.server_port}")
            (root / "runner.json").write_text(json.dumps(config))
            worker = threading.Thread(target=hub.serve_forever, daemon=True)
            worker.start()
            sys.argv = [sys.argv[0], "--root", tmp, "--binary", binary, "run"]
            try:
                assert supervisor.main() == 0 and state.finished.is_set(), (name, state.outcomes, state.log)
                check()
                print("PASS Claude handoff", name, state.outcomes)
            except AssertionError as error:
                # Report every window in one run. The exit status still fails.
                failed.append(name)
                print("FAIL Claude handoff", name, error)
            finally:
                hub.shutdown()
                worker.join(timeout=5)
if failed:
    sys.exit("Claude handoff failed: " + ", ".join(failed))
