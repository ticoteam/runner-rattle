"""Only generated browser-exit labels and fixed metadata go to loopback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
named = dict(synthetic=True, name="fixture", port=443)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, code=200):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        hub = self.server
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
            self.wfile.flush()
            hub.streaming.set()
            seq = 1
            while True:
                topic = hub.events.get(timeout=25)
                if topic is None:
                    return
                seq += 1
                data = json.dumps(dict(kind=topic))
                self.wfile.write(f"id: {seq}\nevent: runner\ndata: {data}\n\n".encode())
                self.wfile.flush()
        elif self.path.endswith("/runners/assignments"):
            self.reply([])
        else:
            self.reply({})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            hub.beats.append(data["capabilities"])
            # Receiving a grant as a bot is independent of sharing an exit.
            return self.reply(dict(browser_exit=False, browser_exit_bots=hub.grants))
        if self.path.endswith("/jobs/claim"):
            try:
                return self.reply(dict(attempt=hub.claims.get_nowait()))
            except queue.Empty:
                return self.reply({})
        if self.path.endswith("/events"):
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path == "/api/v2/fixture-relay":
            hub.requests.append(data)
            slot = data.get("generation")
            if hub.case == "offline":
                return self.reply({}, 503)
            if hub.case == "revoked":
                hub.paused.set()
                hub.release.wait(10)
            if hub.case == "wrong":
                slot = 999
            reply = dict(synthetic=True, generation=slot, allowed=hub.case != "blocked")
            if hub.case == "wrong-port":
                reply["port"] = 80
            return self.reply(reply)
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = data
        self.reply({})


fake = r"""
import json, os, sys
from pathlib import Path
folder = Path(__file__).resolve().parent
for line in sys.stdin:
    item = json.loads(line)
    if item.get("type") != "prompt":
        continue
    answer = os.environ.get("TICO_FIXTURE_BROWSER_EXIT", "none")
    with (folder / "labels").open("a") as trace:
        print(answer, file=trace)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content=answer))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
"""


def exercise(root, hub, enabled):
    cfg = dict(runner_id="exits", capacity=1, synthetic_events=True, synthetic_browser_exits=enabled,
               url=f"http://127.0.0.1:{hub.server_port}")
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(fake)
    hub.grants = ["demo", "other"]
    hub.streaming, hub.paused, hub.release = threading.Event(), threading.Event(), threading.Event()
    hub.claims, hub.events = queue.Queue(), queue.Queue()
    hub.requests, hub.done, hub.beats = [], {}, []
    p = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                         stdout=subprocess.DEVNULL)
    expected = []

    def wait(predicate, label):
        end = time.monotonic() + 12
        while not predicate():
            assert p.poll() is None and time.monotonic() < end, label
            time.sleep(.025)

    def turn(case, result, exit_spec=named, bot="demo", probe=0):
        hub.case = case
        prior = len(hub.requests)
        request = dict(id=case, bot=bot, config=dict(runtime="pi"), prompt="synthetic", lease_seconds=60,
                       fixture_environment=dict(TICO_FIXTURE_BROWSER_EXIT="spoof"))
        if case != "watcher":
            request["browser_exit"] = exit_spec
        hub.claims.put(request)
        hub.events.put("work")
        if case == "revoked":
            assert hub.paused.wait(6)
            hub.grants = ["other"]
            hub.events.put("capacity")
        wait(lambda: case in hub.done, case)
        if case == "revoked":
            hub.release.set()
        row = hub.done[case]
        assert row["outcome"] == ("completed" if result else "failed"), case
        if result:
            assert row["text"] == result, case
            expected.append(result)
        requests = [dict(kind="browser_exit", generation=probe, port=exit_spec["port"])] if probe else []
        assert hub.requests[prior:] == requests, case
        trace = root / "fake/labels"
        assert (trace.read_text().splitlines() if trace.exists() else []) == expected, case

    try:
        wait(lambda: hub.streaming.is_set() and hub.beats, "stream")
        if not enabled:
            turn("disabled", "")
            return
        turn("first", "slot-1", probe=1)
        turn("watcher", "none")
        turn("renamed", "slot-1", dict(named, name="different", port=80), probe=1)
        turn("sibling", "slot-2", bot="other", probe=2)
        turn("port", "", dict(named, port=81))
        turn("extra", "", dict(named, extra="unused"))
        turn("unmarked", "", dict(named, synthetic=False))
        for case in ("offline", "blocked", "wrong", "wrong-port"):
            turn(case, "", probe=1)
        turn("prefixed", "slot-1", bot="bot:demo", probe=1)
        turn("clear", "none", None)
        turn("new", "slot-3", probe=3)
        turn("revoked", "", probe=3)
        turn("unaffected", "slot-2", bot="other", probe=2)
        hub.grants = ["demo", "other"]
        turn("back", "slot-4", probe=4)
    finally:
        hub.release.set()
        hub.events.put(None)
        p.terminate()
        assert p.wait(timeout=10) == 0


for enabled in (False, True):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-exit-", dir="/tmp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                exercise(Path(tmp), server, enabled)
            finally:
                server.shutdown()
                thread.join(timeout=5)
print("Managed synthetic browser exit labels, per-bot revocation and refusal passed")
