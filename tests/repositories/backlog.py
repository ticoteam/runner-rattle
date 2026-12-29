"""First assignment snapshot catches up committed work on local copies only."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from restart import Endpoint


class Handler(Endpoint):
    def do_GET(self):
        if self.path.startswith("/api/v2/runners/me/events?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            # The initial ready event would itself request a full pass.
            # Wait for the cached heartbeat retry first.
            if self.server.wake.wait(14):
                self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n'
                                 b'id: 2\nevent: runner\ndata: {"kind":"assignments"}\n\n')
                self.wfile.flush()
                self.server.close_events.wait(14)
            return
        if self.path.endswith("/runners/assignments"):
            self.server.reads += 1
            return self.answer([dict(bot=bot, burst_guest=bot=="guest", config=dict(runtime="pi"))
                                for bot in ("sync", "sync", "held", "alias", "guest", "diverged")])
        self.answer([])

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/heartbeat"):
            if not self.server.first.is_set():
                self.server.first.set()
                self.server.resume.wait(8)
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.server.reads == 1:
                self.server.retry.set()
            else:
                self.server.second.set()
        self.answer({})


def exercise(root, work, binary, git):
    seed = work / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    (seed / "AGENTS.md").write_text("original")
    git(seed, "add", "AGENTS.md")
    git(seed, "commit", "-qm", "original")
    (work / "sources").mkdir()
    (work / "mirrors").mkdir()
    settings, paths = {}, {}
    for bot in ("sync", "held", "guest", "unassigned", "diverged"):
        source = work / "sources" / bot
        bare = work / "mirrors" / bot
        git(work, "clone", "-q", "--no-local", "--bare", "--", str(seed), str(bare))
        git(work, "clone", "-q", "--no-local", "--", str(bare), str(source))
        (source / "AGENTS.md").write_text("first")
        git(source, "commit", "-qam", "pending")
        (source / "AGENTS.md").write_text("local edit")
        if bot == "diverged":
            other = work / "other"
            git(work, "clone", "-q", "--no-local", "--", str(bare), str(other))
            (other / "AGENTS.md").write_text("ahead")
            git(other, "commit", "-qam", "ahead")
            git(bare, "fetch", "-q", "--", str(other), "main:main")
        paths[bot] = str(source.relative_to(root))
        settings[bot] = dict(source=bot, publish=True)
    paths["alias"] = paths["guest"]
    settings["alias"] = settings["guest"]
    settings["held"]["simulated_failure"] = "!f() { echo 'unavailable' >&2; echo quit=true; }; f"

    def latest(bot):
        return git(work / "mirrors" / bot, "show", "main:AGENTS.md")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.first, hub.resume, hub.second = Event(), Event(), Event()
        hub.retry, hub.wake, hub.close_events = Event(), Event(), Event()
        hub.reads = 0
        cfg = dict(runner_id="test", url=f"http://127.0.0.1:{hub.server_port}", projects_dir="projects",
                   repos=paths, synthetic_backlog=settings, synthetic_events=True)
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[2] / "supervisor.py",
                                 "--root", root, "--binary", binary, "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.first.wait(10) and latest("sync") == "first"
            sync = work / "sources/sync"
            assert (sync / "AGENTS.md").read_text() == "local edit"
            git(sync, "commit", "-qam", "after startup")
            hub.resume.set()
            assert hub.retry.wait(8) and hub.reads == 1, (proc.poll(), hub.reads)
            assert latest("sync") == "first"
            hub.wake.set()
            assert hub.second.wait(8) and hub.reads >= 2
            assert latest("sync") == "first" and latest("diverged") == "ahead"
            assert all(latest(bot) == "original" for bot in ("guest", "held", "unassigned"))
        finally:
            hub.resume.set()
            hub.close_events.set()
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()
