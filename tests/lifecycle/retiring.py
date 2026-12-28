"""Delay one supervisor exit receipt, without pausing the runner or another thread."""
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
        if op == "claim" and len(claimed) < count:
            name = ["first", "replacement", "parallel"][len(claimed)]
            if name == "replacement" and "first" not in outcomes:
                return self.reply({})
            if name == "parallel" and not delayed.is_set():
                return self.reply({})
            bot = "other" if name == "parallel" or (scarce and name == "replacement") else "fixture"
            attempt = dict(id=name, bot=bot, prompt=name, thread_id=bot + "-kept",
                           config=dict(runtime=runtime), lease_seconds=60)
            if name == "replacement":
                if runtime == "claude":
                    attempt["config"]["reasoning_effort"] = "high"
                else:
                    attempt["fixture_environment"] = dict(TICO_FIXTURE_FRESH="changed")
            claimed.append(name)
            return self.reply(dict(attempt=attempt))
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=3))
        if op == "renew":
            if aid == "replacement" and delayed.is_set() and not released.is_set():
                renewals.append(data)
                return self.reply(dict(stop=cancel, lease_seconds=60))
            return self.reply(dict(lease_seconds=60))
        if op == "started":
            starts.append((aid, released.is_set()))
        if op == "events":
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "inputs":
            return self.reply(dict(messages=[]))
        if op == "complete":
            outcomes[aid] = data["outcome"]
            self.reply({})
            if len(outcomes) == count:
                finished.set()
            return
        self.reply({})


class DelayedExit(supervisor.Processes):
    held = None

    def action(self, req):
        assert time.monotonic() < deadline, (claimed, starts, outcomes, len(renewals))
        if req["op"] == "spawn" and req["id"].startswith("turn-"):
            launches.append((req["id"], released.is_set()))
        if req["op"] == "signal" and req["id"] == "turn-first":
            signals.append(req["signal"])
        if finished.is_set() and released.is_set():
            self.stopping = True
        answer = super().action(req)
        if req["op"] == "poll":
            events = answer["events"]
            for item in events.copy():
                if item["id"] == "turn-first" and item["op"] == "exit":
                    self.held = item
                    events.remove(item)
                    delayed.set()
            if self.held:
                ready = len(renewals) >= 2 if scarce else "parallel" in outcomes and renewals
                if ready and (not cancel or "replacement" in outcomes):
                    events.append(self.held)
                    self.held = None
                    released.set()
                else:
                    answer["live"] += 1
        return answer


FAKE = """
import json, os, sys
if scarce:
    assert os.environ["TICO_FIXTURE_TURN_USER"] == "10100"
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "prompt":
        continue
    session = sys.argv[sys.argv.index("--session-id") + 1]
    print(json.dumps(dict(type="session", id=session)))
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content=req["message"]))))
    print(json.dumps(dict(type="agent_settled")), flush=True)
"""

CLAUDE = """
import json, sys
for line in sys.stdin:
    req = json.loads(line)
    name = req["message"]["content"][0]["text"]
    flag = "--resume" if name == "replacement" else "--session-id"
    session = sys.argv[sys.argv.index(flag) + 1]
    print(json.dumps(dict(type="system", subtype="init", session_id=session)))
    print(json.dumps(dict(type="user", isReplay=True, uuid=req["uuid"], session_id=session)))
    print(json.dumps(dict(type="result", subtype="success", result=name)), flush=True)
"""

supervisor.Processes = DelayedExit
binary = str(Path(sys.argv[1]).resolve())
for runtime, cancel, scarce in (("pi", False, False), ("pi", True, False), ("pi", False, True),
                                ("claude", False, False), ("claude", True, False)):
    # With a single synthetic turn label a different thread needs the
    # retiring process's resource, even when their inputs are independent.
    count = 2 if scarce else 3
    delayed, released, finished = threading.Event(), threading.Event(), threading.Event()
    starts, claimed, launches, outcomes, signals, renewals = [], [], [], {}, [], []
    deadline = time.monotonic() + 20
    with tempfile.TemporaryDirectory(prefix="runner-rattle-stop-", dir="/tmp") as tmp:
        root = Path(tmp)
        (root / "fake").mkdir()
        script = CLAUDE if runtime == "claude" else "scarce = " + repr(scarce) + "\n" + FAKE
        (root / "fake" / (runtime + ".py")).write_text(script)
        with HTTPServer(("127.0.0.1", 0), Handler) as hub:
            cfg = dict(runner_id="demo", projects_dir="projects", synthetic_renew_ms=75,
                       capacity=3, keep_warm=True, url=f"http://127.0.0.1:{hub.server_port}")
            if scarce:
                cfg.update(synthetic_turn_users=1, synthetic_integrations=dict(isolated=True))
            (root / "runner.json").write_text(json.dumps(cfg))
            worker = threading.Thread(target=hub.serve_forever, daemon=True)
            worker.start()
            sys.argv = [sys.argv[0], "--root", tmp, "--binary", binary, "run"]
            try:
                assert supervisor.main() == 0 and finished.is_set() and released.is_set()
            finally:
                hub.shutdown()
                worker.join(timeout=5)
    expected = [("first", False)]
    if not scarce:
        expected.append(("parallel", False))
    if not cancel:
        expected.append(("replacement", True))
    assert starts == expected, starts
    assert launches == [("turn-" + name, ready) for name, ready in expected], launches
    assert "KILL" in signals and renewals and all(item == {} for item in renewals)
    wanted = dict(first="completed", replacement="interrupted" if cancel else "completed")
    if scarce:
        assert len(renewals) >= 2
    else:
        wanted.update(parallel="completed")
    assert outcomes == wanted, outcomes
print("Pi and Claude same-thread exit barrier, unrelated progress, concurrent renewal and stop passed")
print("Single synthetic turn label remained reserved until confirmed exit")
