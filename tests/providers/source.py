"""Only synthetic providers and a disposable loopback hub. Two runner lifetimes."""
from contextlib import closing
from http.server import HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from threads import ROOT, Handler
from wire import validate_completion, validate_start

FIRST = ("quota", "capacity", "decline", "retry")
SECOND = ("profile", "epoch", "missing", "resume", "again")
CASES = FIRST + SECOND
FIXTURE = r'''
import json, os, sys
from pathlib import Path
case = os.environ["TICO_FIXTURE_CASE"]
folder = Path(__file__).parent
runtime = Path(__file__).stem

def emit(**event):
    print(json.dumps(event), flush=True)

def read():
    return json.loads(sys.stdin.readline())

def require(name):
    row = read()
    assert row["method"] == name
    return row.get("id")

with (folder / (case + ".log")).open("a") as f:
    print(runtime, file=f)
if runtime == "codex":
    emit(id=require("initialize"), result={})
    require("initialized")
    emit(id=require("thread/start"), result=dict(thread=dict(id="primary-" + case)))
    emit(id=require("turn/start"), result=dict(turn=dict(id="one")))
    emit(method="turn/started", params=dict(threadId="primary-" + case, turn=dict(id="one")))
    emit(method="turn/completed", params=dict(threadId="primary-" + case, turn=dict(
         id="one", status="failed", error=dict(message="usage limit", codexErrorInfo="rateLimitExceeded"))))
else:
    resumed = case in ("resume", "again")
    assert sys.argv[sys.argv.index("--model")+1] == "side-model"
    assert sys.argv[sys.argv.index("--effort")+1] == "high"
    if resumed:
        thread = "side-" + ("quota" if case == "resume" else "capacity")
        assert sys.argv[sys.argv.index("--resume")+1] == thread
    else:
        assert (folder / (case + ".permitted")).exists()
        thread = "side-" + case
    read()
    emit(type="system", subtype="init", session_id=thread)
    if resumed or case == "retry":
        emit(type="result", result="done")
    else:
        block = dict(type="tool_use", name="Read", id="worked", input={})
        emit(type="assistant", message=dict(id="demo", content=[block]))
        emit(type="user", message=dict(content=[dict(type="tool_result", tool_use_id="worked")]))
        emit(type="result", is_error=True, result="synthetic refusal",
             api_error_status=529 if case == "capacity" else 429)
sys.stdin.read()
'''


class SourceHub(Handler):
    def do_POST(self):
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        if action == "claim":
            if hub.index == hub.limit or len(hub.done) != hub.index:
                self.reply({})
                return
            case = CASES[hub.index]
            hub.index += 1
            original = case if case in FIRST else ("capacity" if case == "again" else "quota")
            fallback = dict(harness="claude", model="side-model", reasoning_effort="high")
            job = dict(id=case, job_id="job-" + original, bot="bot-" + original,
                       config=dict(runtime="codex", model="main", fallback=fallback),
                       bot_session_epoch=3, fixture_environment=dict(TICO_FIXTURE_CASE=case),
                       lease_seconds=90, prompt=case)
            if case in SECOND:
                saved = dict(hub.saved[original])
                job["source_continuation"] = saved
                if case == "profile":
                    saved["profile"] = "another"
                elif case == "epoch":
                    job["bot_session_epoch"] = 4
                elif case == "missing":
                    job["job_id"] = "another"
            self.reply(dict(attempt=job))
        elif action == "events":
            self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        elif action == "heartbeat":
            self.reply(dict(turns_at_once=1, features=hub.features))
        elif action == "thread":
            key = self.headers.get("Idempotency-Key")
            if row.get("source_pending"):
                hub.calls[aid].append(("pending", row, key))
                if aid != "decline":
                    (hub.folder / (aid + ".permitted")).touch()
                self.reply({}, 409 if aid == "decline" else 200)
            else:
                hub.calls[aid].append(("confirmed", row, key))
                hub.saved[aid] = row["source_continuation"]
                self.reply({}, 503 if aid == "retry" else 200)
        elif action in ("started", "complete"):
            hub.calls[aid].append((action, row, None))
            if action == "complete":
                hub.done[aid] = row
            self.reply({})
            if len(hub.done) == hub.limit:
                hub.end.set()
        else:
            self.reply({})


def run(root, binary, hub):
    hub.folder = root / "fake"
    hub.folder.mkdir()
    for name in ("claude", "codex"):
        (hub.folder / (name + ".py")).write_text(FIXTURE)
    hub.features = dict(source_continue=True, attempt_thread=True, capacity_continue=True)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="src", projects_dir="projects",
               token="synthetic", keep_warm=False, capacity=1, features=hub.features)
    (root / "runner.json").write_text(json.dumps(cfg))
    for limit in (len(FIRST), len(CASES)):
        hub.limit = limit
        hub.end.clear()
        child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(35), f"source runs stuck at {hub.index}"
            child.terminate()
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        if limit == len(FIRST):
            assert set(hub.saved) == {"quota", "capacity", "retry"}, "no confirmed source"
    with closing(sqlite3.connect(root / "state-src/runner.sqlite")) as db:
        sessions = {(bot, name, runtime): sid for bot, name, runtime, sid in db.execute(
            "SELECT bot,conversation,runtime,thread FROM sessions")}
    for case in CASES:
        row, calls = hub.done[case], hub.calls[case]
        validate_completion(row)
        validate_start(calls[0][1])
        trace = hub.folder / (case + ".log")
        ran = trace.read_text().splitlines() if trace.exists() else []
        stages = [name for name, _, _ in calls]
        if case in FIRST:
            assert ran == (["codex"] if case == "decline" else ["codex", "claude"]), "fallback prompt " + case
            posted = {"decline": 0, "retry": 2}.get(case, 1)
            assert stages == ["started", "pending"] + ["confirmed"] * posted + ["complete"], "handoff order " + case
            assert calls[1][2] == "source-pending:" + case + ":claude"
            assert calls[1][1]["thread_id"] != "primary-" + case
            assert sessions["bot-" + case, "bot", "codex"] == "primary-" + case
            if case != "decline":
                saved = dict(thread_id="side-" + case, runtime="claude", harness="claude",
                             model="side-model", reasoning_effort="high", profile="", epoch=["", 3])
                assert hub.saved[case] == saved
                for _, data, key in calls[2:-1]:
                    assert key == "source-thread:" + case + ":claude"
                    assert data == dict(thread_id="side-" + case, source_continuation=saved)
                assert sessions["bot-" + case, "source:job-" + case, "claude"] == "side-" + case
                if case != "retry":
                    assert row["source_continuation"] == saved
                    assert row["continues" if case == "capacity" else "limited"] is True
            assert row["outcome"] == ("completed" if case == "retry" else "failed")
        else:
            assert stages == ["started", "complete"]
            should_run = case in ("resume", "again")
            assert ran == (["claude"] if should_run else []), "strict source " + case
            assert row["outcome"] == ("completed" if should_run else "interrupted")
            assert calls[0][1]["thread_id"] == ("side-capacity" if case == "again" else "side-quota")
        print("PASS source handoff", case)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), SourceHub) as hub:
        hub.done, hub.saved, hub.index, hub.end = {}, {}, 0, Event()
        hub.calls = {case: [] for case in CASES}
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
