"""A managed Codex child can first record an input while answering interrupt."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from restart import Endpoint

CODEX = r"""
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])

def log(action):
    with (root / "trace").open("a") as f:
        print(action, file=f)

def emit(**values):
    print(json.dumps(values), flush=True)

log("process")
for line in sys.stdin:
    request = json.loads(line)
    op = request["method"]
    log(op)
    if op == "initialize":
        emit(id=request["id"], result={})
    elif op == "thread/start":
        emit(id=request["id"], result=dict(thread=dict(id="cut-thread")))
    elif op == "turn/start":
        emit(id=request["id"], result=dict(turn=dict(id="cut-turn")))
        emit(method="turn/started", params=dict(threadId="cut-thread", turn=dict(id="cut-turn")))
    elif op == "turn/steer":
        params = request["params"]
        assert params["clientUserMessageId"] == "m-late" and params["expectedTurnId"] == "cut-turn"
        assert "Also add Q3." in params["input"][0]["text"]
        emit(id=request["id"], result={})
        log("accepted")
    elif op == "turn/interrupt":
        assert request["params"]["turnId"] == "cut-turn"
        if (root / "late").exists():
            log("read")
            emit(method="item/started", params=dict(threadId="cut-thread", turnId="cut-turn",
                 item=dict(type="userMessage", clientId="m-late")))
        emit(id=request["id"], result={})
        emit(method="turn/completed", params=dict(threadId="cut-thread",
             turn=dict(id="cut-turn", status="interrupted")))
        log("interrupted")
"""


class Hub(Endpoint):
    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        op = self.path.split("/")[-1]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=2))
        if op == "claim":
            if not hub.sent:
                hub.sent = True
                return self.answer(dict(attempt=dict(id="a-cut", bot="fixture", job_id="j-cut",
                    prompt="Sum up the quarter.", lease_seconds=120, config=dict(runtime="codex"),
                    message=dict(id="m-first", body="Sum up the quarter.", from_actor="human:fixture"))))
            if hub.expire.is_set() and not hub.expired:
                hub.expired = True
                return self.answer(dict(burst_lease=dict(confirmed_at_ms=1, run_seconds=1, draining=False)))
        if op == "started":
            hub.starts.append(body)
        if op == "inputs":
            return self.answer(dict(messages=[dict(id="m-late", body="Also add Q3.", from_actor="human:fixture")]))
        if op == "ack":
            hub.acks.append((self.path.split("/")[-2], self.headers.get("Idempotency-Key")))
        if op == "events":
            hub.events.extend(body["events"])
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if op == "complete":
            hub.final.append(body)
            hub.done.set()
        self.answer({})


def exercise(binary, cut, late):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-cut-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/codex.py").write_text(CODEX)
        (root / "trace").touch()
        if late:
            (root / "late").touch()
        state = root / "state-cut"
        (root / "runner.json").write_text(json.dumps(dict(runner_id="cut", capacity=2,
            stop_drain=cut in ("int-draining", "term-int", "term-term"),
            url=f"http://127.0.0.1:{hub.server_port}")))
        hub.expire, hub.done = threading.Event(), threading.Event()
        hub.expired = hub.sent = False
        hub.acks, hub.starts, hub.events, hub.final = [], [], [], []
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
            "--binary", binary, "--root", root, "run"], stdout=subprocess.DEVNULL)

        def actions():
            return (root / "trace").read_text().splitlines()

        def query(sql):
            with closing(sqlite3.connect((state / "runner.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
                return db.execute(sql).fetchall()

        def phase():
            return query("SELECT message_id,phase FROM inputs WHERE attempt_id='a-cut'")

        try:
            deadline = time.monotonic() + 15
            while "accepted" not in actions() or phase() != [("m-late", "steered")]:
                assert proc.poll() is None and time.monotonic() < deadline, (cut, late, actions(), hub.acks)
                time.sleep(.01)
            assert not hub.acks and not hub.final and "turn/interrupt" not in actions()
            if cut in ("term-int", "term-term"):
                proc.terminate()
                time.sleep(.25)
                assert "turn/interrupt" not in actions() and proc.poll() is None
                proc.send_signal(signal.SIGINT if cut == "term-int" else signal.SIGTERM)
            elif cut == "term":
                proc.terminate()
            elif cut.startswith("int"):
                proc.send_signal(signal.SIGINT)
            else:
                hub.expire.set()
            assert hub.done.wait(18), (cut, late, hub.expired, actions(), phase(), hub.acks, proc.poll())
            if cut == "drain":
                proc.terminate()
            assert proc.wait(timeout=12) == 0
            trace = actions()
            counts = {k: trace.count(k) for k in ("process", "turn/start", "turn/steer", "accepted",
                                                   "turn/interrupt", "read", "interrupted")}
            print("cutoff", cut, "late" if late else "unread", counts, "acks", len(hub.acks), phase(), flush=True)
            assert counts.pop("read") == int(late) and set(counts.values()) == {1}
            assert trace.index("accepted") < trace.index("turn/interrupt") < trace.index("interrupted")
            if late:
                assert trace.index("turn/interrupt") < trace.index("read") < trace.index("interrupted")
            assert hub.expired == (cut == "drain")
            assert len(hub.starts) == len(hub.final) == 1
            assert hub.acks == ([("m-late", "input-ack:a-cut:m-late")] if late else [])
            rows = query("SELECT phase,completion FROM attempts WHERE id='a-cut'")
            assert len(rows) == 1 and rows[0][0] == "synced"
            for result in (hub.final[0], json.loads(rows[0][1])):
                assert result["outcome"] == "interrupted"
                assert result.get("undelivered") == (None if late else ["m-late"])
            assert [r["seq"] for r in hub.events] == list(range(1, hub.final[0]["last_seq"] + 1))
            expected = ["dispatching", "steered"] + (["applied", "acked"] if late else ["carried"])
            journal = (state / "inputs-a-cut.ndjson").read_text().splitlines()
            assert [json.loads(row) for row in journal] == [dict(id="m-late", phase=p) for p in expected]
            assert phase() == [("m-late", expected[-1])]
        finally:
            if proc.poll() is None:
                proc.terminate()
                time.sleep(.1)
                proc.terminate()
                proc.wait(timeout=15)
            hub.shutdown()


if __name__ == "__main__":
    for cutoff in ("int", "int-draining", "term", "term-int", "term-term", "drain"):
        for recorded in (False, True):
            exercise(sys.argv[1], cutoff, recorded)
