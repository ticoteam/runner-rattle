"""Exercise the runner contract with the pinned public corpus and actual loopback traffic."""
from collections import Counter, defaultdict
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from urllib.parse import parse_qs, urlsplit
from contract import Schema, Draft202012Validator
from restart import Endpoint

assert __debug__
BINARY = Path(sys.argv[1]).resolve()
ROOT = Path(sys.argv[2]) / "contracts/runner"
REQUEST = Schema(ROOT / "requests.json")
ANSWER = Schema(ROOT / "wire.json")
WIRE = json.loads((ROOT / "wire.json").read_text())
ENDPOINTS = WIRE["endpoints"]
CORE = set("heartbeat claim start_place started events renew complete runner_events".split())
assert CORE <= ENDPOINTS.keys()


def fixture(name):
    return json.loads((ROOT / "fixtures" / (name + ".json")).read_text())["answer"]


def read(rows):
    data = "".join(json.dumps(r) + "\n" for r in rows)
    output = subprocess.check_output([BINARY, "--wire"], text=True, input=data, timeout=30)
    results = list(map(json.loads, output.splitlines()))
    assert len(results) == len(rows)
    return results


def replay():
    dirs = [ROOT / "fixtures", *sorted((ROOT / "releases").glob("*/fixtures"))]
    files = [p for d in dirs for p in sorted(d.glob("*.json"))]
    rows = [json.loads(p.read_text()) for p in files]
    assert len(dirs) > 1 and all(len(list(d.glob("*.json"))) >= 20 for d in dirs)
    current = {}
    for path, row, result in zip(files, rows, read(rows)):
        endpoint, status, body = row["endpoint"], row["status"], row["answer"]
        assert endpoint in CORE
        if status != 200:
            assert result["code"] == body["error"]["code"]
            assert result["detail"] == body["error"]["detail"]
            assert result["retryable"] == (status == 429 or 500 <= status < 600)
        else:
            assert result.get("ok"), path.name
        if path.parent != dirs[0]:
            continue
        current[path.stem] = result
        spec = ENDPOINTS[endpoint]
        if endpoint == "runner_events":
            ANSWER.check(spec["stream"][path.stem.split(".")[1]], body)
        else:
            if path.stem == "heartbeat.unknown-field":
                REQUEST.bad(spec["request"], row["request"])
            elif status == 200:
                REQUEST.check(spec["request"], row["request"])
            ANSWER.check(WIRE["error"] if status != 200 else spec["answer"], body)
    beat = current["heartbeat.ok"]
    assert beat["start_places"] and beat["worktree_record_stamp"] and "worktree_actions" in beat
    assert current["claim.attempt"]["assigned"] and not current["claim.paused"]["assigned"]
    assert current["claim.paused"]["paused"] and current["renew.stop"]["stop"]
    assert current["renew.stop"]["lease_seconds"] is not None
    assert current["runner_events.ready"]["seq"] >= 0 and "release" in current["runner_events.ready"]
    assert current["runner_events.work"]["bots"] == ["ops"] and current["runner_events.work"]["kind"] == "work"
    print("Contract replies", len(files), "sets", len(dirs), "host jsonschema", bool(Draft202012Validator), flush=True)


def controls():
    invalid = [
        ("Started", {}), ("Started", {"thread_id": None}), ("Started", {"thread_id": ""}),
        ("Started", {"thread_id": "x"*201}), ("Started", {"thread_id": "x", "harness_allocated": None}),
        ("StartPlace", {"waiting": "arbitrary"}), ("StartPlace", {"waiting": "computer busy: memory 101%"}),
        ("Empty", {"stop": True}), ("Claim", {"busy_lanes": ["x"]}),
        ("Completion", dict(outcome="done", last_seq=1)),
        ("Completion", dict(outcome="failed", last_seq=1, error="x")),
        ("Completion", dict(outcome="completed", last_seq=1, thread_id="x")),
        ("Completion", dict(outcome="completed", last_seq=1, limited=None)),
        ("EventBatch", dict(events=[])), ("Event", dict(seq=0, kind="delta", payload={})),
        ("Event", dict(seq=1, kind="turn_completed", payload={})),
        ("Event", dict(seq=1, kind="turn_failed", payload={})),
        ("Event", dict(seq=1, kind="message", payload=[])),
        ("Heartbeat", dict(version="dev", platform="linux", capabilities=["invented"])) ]
    for name, value in invalid:
        REQUEST.bad(name, value)
    REQUEST.check("Started", {"thread_id": "t"})
    REQUEST.check("Completion", dict(outcome="failed", last_seq=0, load_snapshot=None))
    bad = [("start_place", {"stop": True}), ("events", {"ack_seq": "seven"}),
           ("events", {"ack_seq": True}), ("heartbeat", {"start_places": 1}),
           ("heartbeat", {"compute_jobs": [{"id": "a"}]}), ("claim", {"attempt": []}),
           ("claim", {"burst_lease": {"run_seconds": 5}}), ("renew", {"stop_reason": 1}),
           ("runner", {"run_id": "a", "attempt_id": "b"}), ("runner", {"bots": None}),
           ("ready", {"seq": "old"}), ("renew", {"lease_seconds": "60"})]
    good = [("heartbeat", {}), ("heartbeat", {"model_exit": True}),
            ("renew", {"lease_seconds": 90, "spare": {"a": 1}}), ("runner", {"run_id": "a"}),
            ("runner", {"kind": "not-yet-known"})]
    response = read([dict(endpoint=k, answer=v, status=200) for k, v in bad+good])
    assert all(r == dict(code="protocol", retryable=False) for r in response[:len(bad)])
    new = response[len(bad):]
    assert all(v["ok"] for v in new) and "model_exit" not in new[0] and new[1]["model_exit"]
    assert new[2]["lease_seconds"] == 90 and new[3]["attempt_id"] == "a"
    print("Rejected outbound controls", len(invalid), "bad replies", len(bad), flush=True)


PI = r'''
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["HOME"])
thread = sys.argv[sys.argv.index("--session-id")+1]
for line in sys.stdin:
    msg = json.loads(line)
    if msg["type"] != "prompt":
        continue
    with (root/"launches").open("a") as log:
        print(thread, os.getpid(), file=log)
    def emit(**data):
        print(json.dumps(data), flush=True)
    emit(type="session", id=thread)
    if "hold-fixture" in msg["message"]:
        while not (root/"release").exists():
            time.sleep(.02)
    if "limit-fixture" in msg["message"]:
        emit(type="message_end", message=dict(role="assistant", stopReason="error", errorMessage="usage limit"))
    else:
        emit(type="message_update", assistantMessageEvent=dict(type="text_delta", delta="reply"))
        emit(type="message_end", message=dict(role="assistant", content="reply", usage=dict(input=4,output=1)))
    emit(type="agent_settled")
'''
CLAUDE = r'''
import json, sys
for line in sys.stdin:
    if json.loads(line)["type"] == "user":
        print(json.dumps(dict(type="result", result="fallback reply", is_error=False)), flush=True)
'''


def job(index):
    result = fixture("claim.attempt")
    a = result["attempt"]
    assert "thread_id" not in a and a["start_reservation_seconds"] == 180
    a["id"] = a["id"][:-1] + str(index+1)
    a["config"].update(runtime="pi", harness="pi", model="fixture")
    a["message"]["body"] = ["hold-fixture", "queued-fixture", "warm-fixture", "limit-fixture"][index]
    if index == 1:
        a["bot"] = "queued"
        a["message"].update(from_actor="bot:ops", sender_id="bot:ops")
    if index == 2:
        del a["start_reserved"]
    if index == 3:
        a["bot"] = "limit"
        a["config"]["fallback"] = dict(harness="claude", model="synthetic")
    ANSWER.check("ClaimAnswer", result)
    return result


class Strict(Endpoint):
    def do_GET(self):
        try:
            self.stream()
        except (ConnectionResetError, BrokenPipeError):
            return
        except Exception as e:
            self.server.problem = e
            self.server.done.set()

    def stream(self):
        h = self.server
        parts = urlsplit(self.path)
        if parts.path != ENDPOINTS["runner_events"]["path"]:
            return self.answer([])
        assert self.headers["Accept"] == "text/event-stream"
        query = parse_qs(parts.query)
        assert query["kind"] == ["linux"] and query.keys() <= {"kind", "after"}
        h.seen["runner_events"] += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for name, value in [("ready", fixture("runner_events.ready")), ("runner", fixture("runner_events.work"))]:
            self.frame(name, value)
        seq = 17
        while not h.done.wait(.4):
            seq += 1
            self.frame("runner", dict(seq=seq, kind="work", bots=[]))

    def frame(self, event, data):
        ANSWER.check(ENDPOINTS["runner_events"]["stream"][event], data)
        self.wfile.write(f"id: {data['seq']}\nevent: {event}\ndata: {json.dumps(data)}\n\n".encode())
        self.wfile.flush()

    def do_POST(self):
        try:
            self.handle_body()
        except Exception as e:
            self.server.problem = e
            self.server.done.set()
            self.close_connection = True

    def handle_body(self):
        h = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        data = json.loads(raw)
        aid = self.path.split("/")[-2]
        channel = next((k for k in CORE if self.path == ENDPOINTS[k]["path"].replace("{aid}", aid)), "")
        if not channel:
            assert self.path.endswith(("/inputs", "/goal")), self.path
            return self.answer({})
        schema = ENDPOINTS[channel]
        assert schema["method"] == "POST"
        REQUEST.check(schema["request"], data)
        key = self.headers["Idempotency-Key"]
        assert key and self.headers["Content-Type"] == "application/json"
        h.seen[channel] += 1
        now = time.monotonic()
        if channel == "heartbeat":
            answer = dict(fixture("heartbeat.ok"), turns_at_once=2)
        elif channel == "claim":
            assert data["start_places"]
            i = len(h.claimed)
            answer = fixture("claim.idle")
            if i == 0 or (i == 1 and (h.root/"launches").exists()) or (i in (2, 3) and len(h.finished) == i):
                answer = job(i)
                h.claimed.append((answer["attempt"]["id"], now))
        else:
            i = [x for x, _ in h.claimed].index(aid)
            if channel == "start_place":
                h.places[i].append((now, data))
                answer = fixture("start_place.reserved")
            elif channel == "started":
                h.starts[i].append((key, raw))
                if i == 0 and len(h.starts[i]) == 1:
                    self.close_connection = True
                    return
                if i == 2 and len(h.starts[i]) == 1:
                    refusal = dict(error=dict(code="start_wait", detail="please wait", retryable=False))
                    ANSWER.check("ErrorEnvelope", refusal)
                    encoded = json.dumps(refusal).encode()
                    self.send_response(409)
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                answer = fixture("started.ok")
            elif channel == "renew":
                h.renewed.add(i)
                answer = fixture("renew.ok")
            elif channel == "events":
                batch = data["events"]
                assert key == f"events:{aid}:{batch[0]['seq']}:{batch[-1]['seq']}"
                for event in batch:
                    assert h.events[i].setdefault(event["seq"], event) == event
                answer = dict(ack_seq=batch[-1]["seq"], historical=False)
            else:
                assert channel == "complete" and key == "complete:"+aid
                assert list(h.events[i]) == list(range(1, data["last_seq"]+1))
                assert data["outcome"] == "completed", (i, data["outcome"])
                h.finished[i] = data
                answer = dict(fixture("complete.ok"), attempt_id=aid)
        ANSWER.check(schema["answer"], answer)
        self.answer(answer)
        if len(h.finished) == 4:
            h.done.set()


def exercise(root, h):
    h.root, h.done, h.problem = root, Event(), None
    h.claimed, h.starts, h.places = [], defaultdict(list), defaultdict(list)
    h.events, h.finished, h.renewed, h.seen = defaultdict(dict), {}, set(), Counter()
    (root/"fake").mkdir()
    (root/"fake/pi.py").write_text(PI)
    (root/"fake/claude.py").write_text(CLAUDE)
    config = dict(url=f"http://127.0.0.1:{h.server_port}", runner_id="wire", token="synthetic",
                  projects_dir="projects", synthetic_renew_ms=1000, capacity=2, keep_warm=True,
                  synthetic_events=True, start_places=True, features=dict(load_snapshot=True),
                  synthetic_health=dict(epoch=1704067200, samples=[dict(at_ms=0, cores=2, loadavg="1 2 3")]))
    (root/"runner.json").write_text(json.dumps(config))
    Thread(target=h.serve_forever, daemon=True).start()
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1]/"supervisor.py",
                             "--root", root, "--binary", BINARY, "run"], stdout=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 20
        while len(h.claimed) < 2 and not h.done.wait(.05) and time.monotonic() < until:
            assert proc.poll() is None
        if h.problem: raise h.problem
        assert len(h.claimed) == 2, (h.seen, len(h.claimed))
        assert not h.done.wait(30.1) and not h.starts[1] and not h.places[1]
        (root/"release").touch()
        assert h.done.wait(35), (h.seen, sorted(h.finished), len(h.claimed))
        if h.problem: raise h.problem
        assert set(h.seen) == CORE and {0, 1} <= h.renewed
        assert not h.places[0] and len(h.places[1]) == 1
        assert h.places[1][0][0] - h.claimed[1][1] >= 30
        assert not h.places[1][0][1].get("harness_allocated")
        assert len(h.starts[0]) == 2 and h.starts[0][0] == h.starts[0][1]
        cold = json.loads(h.starts[0][0][1])
        assert "harness_allocated" not in cold and cold["thread_id"]
        assert len(h.places[2]) == len(h.starts[2]) == 2
        assert all(body.get("harness_allocated") is True for _, body in h.places[2])
        warm, retried = h.starts[2]
        assert retried == (warm[0]+":1", warm[1]) and json.loads(warm[1])["harness_allocated"]
        assert len(h.starts[3]) == 1 and h.finished[3]["fallback"] == "claude"
        assert h.finished[3]["text"] == "fallback reply"
        launches = (root/"launches").read_text().splitlines()
        assert len(launches) == 4 and launches[0] == launches[2]
        assert launches[0].split()[0] == cold["thread_id"] == json.loads(warm[1])["thread_id"]
        print("Validated eight live loopback endpoints", dict(h.seen), "grant age",
              round(h.places[1][0][0] - h.claimed[1][1], 3), "s", flush=True)
    finally:
        (root/"release").touch()
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise


replay()
controls()
with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
    with ThreadingHTTPServer(("127.0.0.1", 0), Strict) as server:
        try:
            exercise(Path(folder), server)
        finally:
            server.shutdown()
