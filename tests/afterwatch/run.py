"""Run only isolated fake providers and a loopback test hub."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS))
from fixture_calls import record as record_call
from restart import PI, Endpoint, crash
import claude_stop

BINARY = Path(sys.argv[1]).resolve()
MASK = "synthetic-fixture-4462"
CLAUDE = r"""
import json, os, pathlib, subprocess, sys, time
root = pathlib.Path(os.environ['HOME'])
with (root/'started').open('a') as launches:
    launches.write("started\n")
store = root / os.environ['TICO_FIXTURE_WATCH_DIR']
aid = os.environ['TICO_FIXTURE_WATCH_ID']
assert json.loads(sys.stdin.readline())['type'] == 'user'
code = '''
import pathlib, sys, time
while not pathlib.Path(sys.argv[1]).exists():
    time.sleep(.02)
sys.exit(7)
'''
kept = []
for name in ('first', 'second'):
    (store / f'watch-{aid}-{name}.txt').write_text('abc' * 900 + ' synthetic-fixture-4462 final')
    proc = subprocess.Popen([sys.executable, '-I', '-c', code, root / 'release'], start_new_session=True)
    kept.append(dict(pid=proc.pid, task_id=name, description='run synthetic-fixture-4462',
                     command='synthetic-fixture-4462', ci_watch=name=='first'))
if (root / 'timed').exists():
    def emit(**row):
        print(json.dumps(row), flush=True)
    block = dict(type="tool_use", id="call", name="Bash",
                 input=dict(command="gh pr checks 41 --watch", run_in_background=True))
    emit(type="assistant", message=dict(id="m", content=[block]))
    emit(type="system", subtype="task_started", task_id="first", tool_use_id="call")
    emit(type="system", subtype="background_tasks_changed", tasks=[
        dict(task_id=t["task_id"], task_type="local_bash", description="generated", fixture_pid=t["pid"])
        for t in kept])
    (root / "answered").write_text(str(time.monotonic()))
    emit(type="result", subtype="success", result="answer ready")
else:
    print(json.dumps(dict(type='fixture_background_kept', kept=kept)), flush=True)
time.sleep(30)
"""
LATE = PI + """
    while not (home/'late').exists():
        time.sleep(.01)
    emit(type='fixture_late_reply', text='reply synthetic-fixture-4462', asked=['synthetic-fixture-4462?'])
"""


class Hub(Endpoint):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        path = self.path[8:]
        hub = self.server
        if path == "runners/heartbeat":
            return self.answer(dict(turns_at_once=1))
        if path == "jobs/claim" and not hub.claimed:
            hub.claimed = True
            runtime = "pi" if hub.mode == "late" else "claude"
            return self.answer(dict(attempt=dict(id="watch", bot="bot", prompt="synthetic",
                thread_id="demo", config=dict(runtime=runtime, background_wait_s=0.4), lease_seconds=90)))
        if path == "attempts/watch/events":
            return self.answer(dict(ack_seq=json.loads(body)["events"][-1]["seq"]))
        if path == "attempts/watch/complete":
            hub.result = json.loads(body)
            hub.completed.set()
        if path in ("attempts/watch/background-done", "attempts/watch/late-reply"):
            hub.posts.append((self.headers.get("Idempotency-Key"), body))
            if len(hub.posts) == 1:
                self.send_response(503)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.answer(dict(woke=True))
            hub.done.set()
            return
        self.answer({})


def exercise(root, hub, mode):
    hub.mode, hub.posts = mode, []
    hub.claimed = mode in ("restored", "legacy")
    hub.completed, hub.done = threading.Event(), threading.Event()
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    state = root / "state-test"
    state.mkdir()
    journal = state / "background.json"
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(CLAUDE)
    if mode == "timed":
        (root / "timed").touch()
    (root / "fake/pi.py").write_text(LATE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", runner_id="test",
               projects_dir="projects", synthetic_afterwatch=True, synthetic_watch_retry_ms=100,
               synthetic_watch_limit_ms=1500 if mode == "limit" else 12000,
               synthetic_watch_grants=[MASK], keep_warm=mode=="late")
    (root / "runner.json").write_text(json.dumps(cfg))
    if hub.claimed:
        entry = dict(aid="watch", bot="bot", session="demo",
                     commands=[dict(pid=99, task_id="old", description=MASK, command=MASK)])
        if mode == "restored":
            entry["secrets"] = True
            entry["commands"][0]["description"] = "safe"
        journal.write_text(json.dumps([entry]))
        (state / "watch-watch-old.txt").write_text(MASK)
        (state / "watch-watch.status").write_text("claude 98\n98 -9\n99 3\n")
    (root / "append").touch()
    command = [sys.executable, TESTS.parent / "supervisor.py", "--root", root, "--binary", BINARY, "run"]
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    try:
        if mode in ("normal", "limit", "late", "crash", "timed"):
            assert hub.completed.wait(8), (mode, proc.poll())
            if mode == "late":
                (root / "late").touch()
            else:
                assert MASK not in journal.read_text()
                if mode == "timed":
                    assert time.monotonic() - float((root / "answered").read_text()) >= .39
                    assert hub.result["outcome"] == "completed" and hub.result["text"] == "answer ready"
                    assert (root / "started").read_text().splitlines() == ["started"]
                if mode in ("normal", "timed"):
                    assert not hub.done.is_set()
                    (root / "release").touch()
                if mode == "crash":
                    assert not hub.posts
                    crash(proc, BINARY)
                    assert journal.is_file()
                    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL)
        assert hub.done.wait(10), (mode, proc.poll())
        until = time.monotonic() + 4
        while journal.exists():
            assert time.monotonic() < until
            time.sleep(.02)
        assert len(hub.posts) == 2 and hub.posts[0] == hub.posts[1]
        key, raw = hub.posts[1]
        assert MASK.encode() not in raw
        data = json.loads(raw)
        if mode == "late":
            assert key == "late-reply:watch" and data["text"].startswith("reply ")
            assert len(data["asked"]) == 1 and data["asked"][0].endswith("?")
        else:
            assert key == "background-done:watch"
            commands = data["commands"]
            if mode in ("restored", "legacy"):
                assert commands[0]["exit"] == 3 and "withheld" in commands[0]["tail"]
                if mode == "legacy":
                    assert commands[0]["description"] == "A background command"
            elif mode == "crash":
                assert len(commands) == 2 and (root / "started").read_text().splitlines() == ["started"]
                assert all("withheld" in c["tail"] and c["exit"] == -9 for c in commands)
            else:
                assert len(commands) == 2 and [c["ci_watch"] for c in commands] == [True, False]
                for item in commands:
                    assert item["exit"] == (-9 if mode == "limit" else 7)
                    assert item["killed"] == (mode == "limit")
                    assert len(item["tail"]) == 2000 and item["tail"].endswith(" final")
    finally:
        proc.terminate()
        assert proc.wait(timeout=10) == 0
        hub.shutdown()
    print("background notification fixture passed", mode, flush=True)


for case in ("normal", "timed", "limit", "legacy", "restored", "late", "crash"):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as server:
            exercise(Path(directory), server, case)

sys.exit(record_call(claude_stop.main, BINARY))
