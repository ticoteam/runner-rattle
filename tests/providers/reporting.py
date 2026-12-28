"""Change the follower's feature set while a real fake provider waits."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Event

from windows import LABEL_CHILD, Handler, ROOT
from wire import validate_completion

barrier = '''
from pathlib import Path
import os, time
root = Path(os.environ["HOME"])
(root / "open").touch()
deadline = time.monotonic() + 15
while not (root / "answer").exists():
    assert time.monotonic() < deadline
    time.sleep(.01)
'''
marker = 'reason = dict(message="Request refused"'
assert LABEL_CHILD.count(marker) == 1
child = LABEL_CHILD.replace(marker, barrier + marker)


class Flags(Handler):
    def do_GET(self):
        if self.path != "/api/v2/runners/desired?kind=linux":
            return super().do_GET()
        h = self.server
        if h.completions:
            h.replay_polls += 1
            enabled = not h.final
        elif (h.root / "open").exists():
            h.live += 1
            # Each new GET follows consumption of the preceding answer.
            if h.live == 3:
                (h.root / "answer").touch()
            if h.blip and h.live > 1:
                return self.reply({}, 503)
            enabled = h.final
        else:
            h.initial += 1
            enabled = not h.final
        self.reply(dict(version="", features=dict(run_failure=enabled, limit_resets_at=enabled)))

    def do_POST(self):
        h = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        data = json.loads(raw)
        op = self.path.split("/")[-1]
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if op == "claim" and not h.sent:
            h.sent = True
            return self.reply(dict(attempt=dict(id="limited", prompt="today", bot="demo",
                                                lease_seconds=60, config=dict(runtime="codex"))))
        if op == "events":
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "started":
            h.starts += 1
        if op == "complete":
            h.completions.append((self.headers.get("Idempotency-Key"), raw))
            if len(h.completions) == 1:
                return self.reply({}, 503)
            h.at_retry = h.replay_polls
            self.reply({})
            h.done.set()
            return
        self.reply({})


def exercise(root, hub, enabled, blip):
    hub.root, hub.final, hub.blip = root, enabled, blip
    hub.initial = hub.live = hub.replay_polls = hub.starts = 0
    hub.sent, hub.completions, hub.done = False, [], Event()
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="flags", capacity=1,
               synthetic_updates=True, update_poll_ms=100, kind="linux",
               synthetic_codex_zone=[dict(at=0, minutes=120)], fixture_epoch_s=1760000000)
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    (root / "fake/codex.py").write_text(child)
    runner = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root,
                               "--binary", Path(sys.argv[1]).resolve(), "run"], stdout=subprocess.DEVNULL)
    try:
        assert hub.done.wait(25), (hub.initial, hub.live, runner.poll())
    finally:
        runner.terminate()
        assert runner.wait(timeout=10) == 0
    assert hub.initial and hub.live >= 3 and hub.at_retry >= 2 and hub.starts == 1
    first, retry = hub.completions
    assert first == retry and first[0] == "complete:limited"
    result = json.loads(first[1])
    validate_completion(result)
    assert result["outcome"] == "failed" and result["limited"] is True
    assert ("limit_resets_at" in result) == enabled and ("failure" in result) == enabled, result
    if enabled:
        assert result["limit_resets_at"] == "2025-10-09T13:38:00+00:00"
        assert result["failure"]["kind"] == "usage_limit"
    db = root / "state-flags/runner.sqlite"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        phase, body = conn.execute("SELECT phase,completion FROM attempts WHERE id='limited'").fetchone()
        saved = json.loads(body)
        # The journal retains internal thread and error fields.
        assert phase == "synced" and {k: v for k, v in saved.items() if k not in ("thread_id", "error")} == result
    print("Desired reporting", not enabled, "to", enabled, "503", blip, "live polls", hub.live,
          "post-seal polls", hub.at_retry, "identical replay", len(first[1]), flush=True)


for final in (True, False):
    for transient in (False, True):
        with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
                ThreadingHTTPServer(("127.0.0.1", 0), Flags) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                exercise(Path(tmp), server, final, transient)
            finally:
                server.shutdown()
