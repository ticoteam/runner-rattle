"""Ordinary and personal Make page attempts must have isolated workspaces."""
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread, Event
import tempfile
import json
import subprocess
import sys
import time
from restart import Endpoint

assert __debug__
PI = r"""
import os, sys, json
from pathlib import Path
root = Path(os.environ["HOME"])
cwd = Path.cwd()
assert cwd == Path(os.environ["HUB_WORKSPACE"]) == Path(os.environ["TICO_PROJECTS_DIR"])
assert "TICO_LEASE_FILE" not in os.environ
sessions = Path(sys.argv[sys.argv.index("--session-dir") + 1]).resolve(strict=True)
assert sessions == cwd / "runtime/pi-sessions/assistant"
assert {str(p.relative_to(cwd)) for p in cwd.rglob("*")} == {
    ".tico-make-page-attempt", "runtime", "runtime/pi-sessions", "runtime/pi-sessions/assistant"}
assert not any(p.is_symlink() for p in cwd.rglob("*"))
(sessions / "page.jsonl").write_text("synthetic page session")
aid = (cwd / ".tico-make-page-attempt").read_text()
session = sys.argv[sys.argv.index("--session-id") + 1]
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "prompt":
        continue
    assert "SHARED-CHECKOUT" not in req["message"]
    assert "tico page publish" in req["message"]
    (cwd/"reports").mkdir()
    (cwd/"reports/page.html").write_text("temporary generated output")
    (root / ("page-" + aid)).write_text(json.dumps([str(cwd.relative_to(root)), session]))
    print(json.dumps(dict(type="session", id=session)), flush=True)
    if aid == "failed":
        print(json.dumps(dict(type="error", error=dict(message="synthetic page failure"))), flush=True)
    else:
        print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="page ready"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
    break
"""


class Hub(Endpoint):
    def do_GET(self):
        self.answer([])

    def do_POST(self):
        h = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if "/files/uploads" in self.path:
            h.uploads.append(self.path)
            return self.answer({})
        body = json.loads(raw)
        if self.path.endswith("/heartbeat"):
            h.offers.append("make_page" in body["capabilities"])
        if self.path.endswith("/jobs/claim") and h.queue and len(h.done) + len(h.queue) == 2:
            aid = h.queue.pop(0)
            return self.answer(dict(attempt=dict(
                id=aid, lease_seconds=90, bot="assistant", config=dict(runtime="pi", session="bot"),
                thread_id="shared", personal=aid == "failed", synthetic_lease=True,
                message=dict(body="Make a page", from_actor="human:fixture"),
                conversation=dict(id="private", root_id="private", kind="chat"),
                make_page=dict(task=dict(id="task")), worktrees=[dict(path="projects/main", repo="demo/team")])))
        if self.path.endswith("/started"):
            h.starts.append(body["thread_id"])
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            h.done[self.path.split("/")[-2]] = body["outcome"]
            if len(h.done) == 2:
                h.finished.set()
        self.answer({})


def check(root, h):
    main = root / "projects/main"
    main.mkdir(parents=True)
    (main / "AGENTS.md").write_text("SHARED-CHECKOUT")
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    cfg = dict(runner_id="pages", url=f"http://127.0.0.1:{h.server_port}", capacity=1,
               synthetic_files=True, projects_dir="projects", repos=dict(assistant="projects/main"))
    (root / "runner.json").write_text(json.dumps(cfg))
    h.queue, h.done, h.finished = ["good", "failed"], {}, Event()
    h.starts, h.uploads, h.offers = [], [], []
    Thread(target=h.serve_forever, daemon=True).start()
    cmd = [sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
           "--root", root, "--binary", Path(sys.argv[1]).resolve(), "run"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL)
    try:
        assert h.finished.wait(15), (proc.poll(), h.starts, h.done)
        assert h.done == {"good": "completed", "failed": "failed"}, h.done
        assert h.offers and all(h.offers)
        rooms, sessions = zip(*(json.loads((root / f"page-{aid}").read_text()) for aid in ("good", "failed")))
        assert len(set(rooms)) == len(set(sessions)) == 2 and list(sessions) == h.starts
        assert "shared" not in sessions and not h.uploads
        until = time.monotonic() + 5
        while any((root / name).exists() for name in rooms):
            assert time.monotonic() < until, "scratch was retained"
            time.sleep(.02)
        assert list(main.iterdir()) == [main / "AGENTS.md"]
        assert (main / "AGENTS.md").read_text() == "SHARED-CHECKOUT"
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        h.shutdown()
    assert proc.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
        check(Path(folder), server)
print("Disposable page directories, distinct provider sessions, discarded reports and preserved shared checkout passed")
