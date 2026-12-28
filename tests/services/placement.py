"""Refresh only managed disposable clones from a local fixture repository."""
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


def git(folder, *args):
    env = dict(PATH="/usr/bin:/bin", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", HOME=str(folder))
    return subprocess.run(["git", "-c", "user.email=fixture@example.test", "-c", "user.name=Fixture",
                           *args], cwd=folder, env=env, check=True, timeout=10,
                          text=True, capture_output=True).stdout.strip()


def write(folder, value):
    (folder / "AGENTS.md").write_text(value)
    git(folder, "add", "AGENTS.md")
    git(folder, "commit", "-qm", value)
    return git(folder, "rev-parse", "HEAD")


def wait(predicate):
    end = time.monotonic() + 14
    while not predicate():
        assert time.monotonic() < end, "managed checkout did not reach expected revision"
        time.sleep(.05)


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
            self.wfile.flush()
            self.server.stream.set()
            serial = 1
            while True:
                item = self.server.events.get(timeout=20)
                if item is None:
                    return
                event, sent = item
                serial += 1
                message = json.dumps(dict(kind=event, bots=["demo"]))
                self.wfile.write(f"id: {serial}\nevent: runner\ndata: {message}\n\n".encode())
                self.wfile.flush()
                sent.set()
        elif self.path.endswith("/runners/assignments"):
            self.reply([dict(runner_id="sim", state="active", bot="demo", config=dict(runtime="pi"))])
        else:
            self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            self.server.bots.append(data["readiness"]["bots"]["demo"])
            self.server.offers.append(data["capabilities"])
        if self.path.endswith("/jobs/claim"):
            attempt, self.server.requested = self.server.requested, None
            self.reply(dict(attempt=attempt))
            return
        if self.path.endswith("/events"):
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
            return
        if self.path.endswith("/complete"):
            self.server.ends[self.path.split("/")[-2]] = data
        self.reply({})


def exercise(root, hub, race):
    source = root / "source"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    old = write(source, "one")
    here = root / "projects" / "bot-demo"
    here.parent.mkdir()
    git(root, "clone", "--no-local", "-q", "source", "projects/bot-demo")
    git(here, "remote", "remove", "origin")
    (here / ".git/rattle-managed").write_text(f"source\n{old}\n")
    two = write(source, "two")
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text("""
import json,sys
from pathlib import Path
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        answer = Path("AGENTS.md").read_text()
        print(json.dumps(dict(type="message_end",message=dict(role="assistant",content=answer))),flush=True)
        print(json.dumps(dict(type="agent_settled")),flush=True)
""")
    config = dict(runner_id="sim", projects_dir="projects", repos=dict(demo="projects/bot-demo"),
                  sync_bots=True, synthetic_turn_fetch=True, bot_sources=dict(demo="source"),
                  capacity=1, synthetic_events=race, url=f"http://127.0.0.1:{hub.server_port}")
    (root / "runner.json").write_text(json.dumps(config))
    hub.ends, hub.bots, hub.requested, hub.offers = {}, [], None, []
    hub.stream, hub.events = threading.Event(), queue.Queue()
    def notify(event):
        sent = threading.Event()
        hub.events.put((event, sent))
        assert sent.wait(5)

    def turn(name, generation, expected):
        hub.requested = dict(id=name, generation=generation, bot="demo", prompt="fixture",
                             message=dict(from_actor="human:test"), config=dict(runtime="pi"),
                             lease_seconds=60)
        if race:
            notify("work")
        wait(lambda: name in hub.ends)
        assert hub.ends[name]["outcome"] == "completed" and hub.ends[name]["text"] == expected
        assert not (here / ".git/FETCH_HEAD").exists()
        time.sleep(.15)
    host = Path(__file__).with_name("during_push.py") if race else supervisor
    worker = subprocess.Popen([sys.executable, host, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    try:
        if race:
            assert hub.stream.wait(8)
        turn("first", 1, "two")
        assert git(here, "rev-parse", "HEAD") == two
        assert ("push_hints_v1" in hub.offers[0]) == race
        three = write(source, "three")
        if race:
            assert (root / "fetched").read_text().splitlines() == ["fetch"]
            (root / "arm").touch()
            notify("pushed")
            wait(lambda: (root / "paused").exists())
            assert git(here, "rev-parse", "refs/rattle/fetched") == three
            assert git(here, "rev-parse", "HEAD") == two
            four = write(source, "four")
            notify("pushed")
            (root / "release").touch()
            wait(lambda: len((root / "fetched").read_text().splitlines()) >= 3)
            assert git(here, "rev-parse", "refs/rattle/fetched") == four
            assert git(here, "rev-parse", "HEAD") == two
            assert not (here / ".git/FETCH_HEAD").exists()
            assert (root / "fetched").read_text().splitlines() == ["fetch"] * 3
            turn("fresh", 1, "four")
            assert git(here, "rev-parse", "HEAD") == four
            return
        turn("chat", 1, "two")
        wait(lambda: git(here, "rev-parse", "refs/rattle/fetched") == three)
        assert git(here, "rev-parse", "HEAD") == two
        turn("next", 1, "three")
        assert git(here, "rev-parse", "HEAD") == three
        four = write(source, "four")
        turn("return", 2, "four")
        assert git(here, "rev-parse", "HEAD") == four
        local = write(here, "local")
        write(source, "five")
        turn("diverged", 3, "local")
        wait(lambda: any("kept" in note for note in hub.bots[-1]["warnings"]))
        assert git(here, "rev-parse", "HEAD") == local
    finally:
        (root / "release").touch()
        worker.terminate()
        worker.wait(timeout=10)
        hub.events.put(None)
        assert worker.returncode == 0


for race in (False, True):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-placement-", dir="/tmp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                exercise(Path(tmp), server, race)
            finally:
                server.shutdown()
                thread.join(timeout=5)
print("Managed placement, staged refresh, push during fetch and local divergence preservation passed")
