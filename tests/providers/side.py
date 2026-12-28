"""A task's primary and per-model fallback sessions stay independent."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from wire import validate_completion, validate_events, validate_start

ROOT = Path(__file__).resolve().parents[2]
UNAVAILABLE = {
    "missing": ("absent", "codex", "Subscription profile is missing"),
    "unsupported": ("demo", "pi", "Subscription does not cover this runtime"),
    "signedout": ("other", "codex", "Subscription is signed out"),
}
FAILURES = ("preauth", "managed", "managed_hop", "twospent")
SIGN_IN = ("prehop", "unknownhop", "heldrefusal", "spentrefusal")
CASES = ("initial", "first", "again", "other", "back", "compact", "current", "primary", "final",
         "failed", "legacy", *UNAVAILABLE, *FAILURES, *SIGN_IN)
DOUBLES = r'''
import os, sys, json
from pathlib import Path
case = os.environ["TICO_FIXTURE_CASE"]
provider = Path(__file__).stem
if case == "first":
    assert Path(os.environ["TICO_LEASE_FILE"]).read_text() == "fixture-first"
auth = case in ("prehop", "unknownhop", "heldrefusal", "spentrefusal")
if auth or case in ("preauth", "managed", "managed_hop", "twospent"):
    with Path(__file__).with_name(case + ".log").open("a") as trace:
        print(provider, file=trace)

def send(**event):
    print(json.dumps(event), flush=True)

def receive():
    return json.loads(sys.stdin.readline())

if provider == "codex":
    send(id=receive()["id"], result={})
    assert receive()["method"] == "initialized"
    thread = receive()
    cold = auth or case in ("initial", "preauth", "managed", "managed_hop", "twospent")
    assert thread["method"] == ("thread/start" if cold else "thread/resume")
    if case == "preauth" or auth:
        send(id=thread["id"], error=dict(message="Signed out", codexErrorInfo="unauthorized"))
        sys.stdin.read()
        sys.exit(0)
    if not cold:
        assert thread["params"]["threadId"] == "original"
    send(id=thread["id"], result=dict(thread=dict(id="original")))
    start = receive()
    if case == "compact":
        assert start["method"] == "thread/compact/start"
        send(id=start["id"], result={})
        send(method="thread/compacted", params=dict(threadId="original"))
        start = receive()
    assert start["method"] == "turn/start"
    if case in ("managed", "managed_hop"):
        send(id=start["id"], error=dict(message="invalid value for `approval_policy`: `Granular(internal-field)` is not in the allowed set [OnRequest]"))
        sys.stdin.read()
        sys.exit(0)
    text = start["params"]["input"][0]["text"]
    assert "message-" + case in text
    if case == "primary":
        assert "a turn ran in a separate side session" in text and "checkpoint-data" in text
    if case == "final":
        assert "a turn ran in a separate side session" not in text
    send(id=start["id"], result=dict(turn=dict(id=case)))
    send(method="turn/started", params=dict(threadId="original", turn=dict(id=case)))
    usage = dict(inputTokens=4, cachedInputTokens=1, outputTokens=1, totalTokens=5)
    send(method="thread/tokenUsage/updated", params=dict(threadId="original", turnId=case,
                                                        tokenUsage=dict(last=usage, total=usage)))
    turn = dict(id=case, status="completed")
    if case not in ("initial", "primary", "final"):
        turn.update(status="failed", error=dict(message="Usage limit", codexErrorInfo="rateLimitExceeded"))
    send(method="turn/completed", params=dict(threadId="original", turn=turn))
elif provider == "pi":
    thread = sys.argv[sys.argv.index("--session-id") + 1]
    assert thread != "original"
    text = receive()["message"]
    if case == "prehop":
        assert Path(__file__).with_name("prehop-started").exists()
        assert "message-prehop" in text
        send(type="session", id=thread)
        send(type="message_end", message=dict(role="assistant", content="ok"))
        send(type="agent_settled")
        sys.stdin.read()
        sys.exit(0)
    if case in ("managed_hop", "twospent", "spentrefusal"):
        send(type="session", id=thread)
        send(type="message_end", message=dict(role="assistant", content="", stopReason="error",
             errorMessage="Usage limit", usage=dict(input=2, output=1)))
        send(type="agent_settled")
        sys.stdin.read()
        sys.exit(0)
    resumed = case in ("again", "back", "current")
    assert "checkpoint-data" in text and "message-" + case in text
    assert ("side session is resumed" in text) == resumed
    assert ("pipeline-note" in text) != resumed
    assert ("fresh fallback thread" in text) != resumed
    send(type="session", id=thread)
    send(type="message_end", message=dict(role="assistant", content=case, usage=dict(input=10, output=1)))
    send(type="agent_settled")
else:
    sys.exit(7)
sys.stdin.read()
'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/claim"):
            if hub.index == len(CASES) or hub.index != len(hub.done):
                self.reply({})
                return
            case = CASES[hub.index]
            hub.index += 1
            fallback = dict(harness="pi", model="model-b" if case == "other" else "model-a")
            config = dict(runtime="codex", model="base", fallback=fallback, compact_first=case == "compact")
            job = dict(id=case, bot="agent", config=config, run_session=True, run_notes=True,
                       lease_seconds=90, fixture_environment=dict(TICO_FIXTURE_CASE=case),
                       task=dict(id="job", title="Fixture", checkpoint="checkpoint-data"),
                       conversation=dict(id="room", kind="task"), pipeline_notes=dict(pipeline="pipeline-note"),
                       message=dict(id="now-" + case, body="message-" + case, from_actor="human:tester"),
                       history=[dict(id="prior", body="earlier", from_actor="bot:agent")])
            if case == "initial":
                job["profile"] = "demo"
            if case == "first":
                job["synthetic_lease"] = True
            if case == "final":
                job.update(profile="other", computer_logins_v1=True)
            if case in ("failed", "legacy"):
                # This explicit profile cannot accompany a Pi fallback.
                job.update(profile="demo", run_failure=case == "failed")
            if case in UNAVAILABLE:
                job["profile"], config["runtime"], _ = UNAVAILABLE[case]
            if case in FAILURES:
                job.update(bot=case, run_failure=True)
                config.pop("fallback")
                if case == "managed_hop":
                    config.update(runtime="pi", fallback=dict(harness="codex", model="other"))
                if case == "twospent":
                    job.update(fixture_keys=["OPENROUTER_API_KEY"], fallback_models=[
                        dict(runtime="pi", model="choice", ready=True),
                        dict(runtime="claude", model="extra", ready=True)])
            if case in SIGN_IN:
                job.update(bot=case, run_failure=True)
                if case == "unknownhop":
                    config["fallback"]["harness"] = "unknown"
                if case in ("spentrefusal", "heldrefusal"):
                    config.update(runtime="pi", fallback=dict(harness="codex", model="other"))
                if case == "heldrefusal":
                    config.update(primary_held="2099-01-01T00:00:00Z")
            self.reply(dict(attempt=job))
        elif self.path.endswith("/started"):
            hub.starts.append((self.path.split("/")[-2], data))
            if self.path.endswith("/prehop/started"):
                hub.marker.touch()
            self.reply({})
        elif self.path.endswith("/events"):
            hub.batches.append((self.path.split("/")[-2], data))
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = data
            self.reply({})
            if len(hub.done) == len(CASES):
                hub.end.set()
        elif self.path.endswith("/heartbeat"):
            self.reply(dict(turns_at_once=1))
        else:
            self.reply({})


def run(root, binary, hub):
    (root / "fake").mkdir()
    hub.marker = root / "fake" / "prehop-started"
    for provider in ("codex", "pi", "claude"):
        (root / "fake" / (provider + ".py")).write_text(DOUBLES)
    account = dict(verified=True, synthetic=True, authenticated="ready", account=dict(type="chatgpt"))
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="side", projects_dir="projects",
                  token="synthetic", keep_warm=False, capacity=1, synthetic_accounts=True, default_profile="demo",
                  runtimes=dict(codex=dict(installed=True, profiles=dict(demo=account, other=dict(authenticated="missing")))),
                  profiles=dict(demo=dict(dir="profiles/demo"), other=dict(dir="profiles/other")))
    (root / "runner.json").write_text(json.dumps(config))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(45), f"task session stopped at job {hub.index}"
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
    saved = {}
    state = root / "state-side"
    assert (state / "warm/turn-first/lease-token").read_text() == "", "fallback fixture released"
    assert [aid for aid, _ in hub.starts] == [
        c for c in CASES if c not in UNAVAILABLE and c not in ("preauth", "unknownhop", "heldrefusal")]
    for _, start in hub.starts:
        validate_start(start)
    for _, batch in hub.batches:
        validate_events(batch)
    for case in CASES:
        row = hub.done[case]
        validate_completion(row)
        events = [e for aid, batch in hub.batches if aid == case for e in batch["events"]]
        assert [e["seq"] for e in events] == list(range(1, row["last_seq"] + 1))
        if case in SIGN_IN:
            trace = (root / "fake" / (case + ".log")).read_text().splitlines()
            expected = {"prehop": ["codex", "pi"], "spentrefusal": ["pi", "codex"]}.get(case, ["codex"])
            assert trace == expected, "login launches " + case
            refused, = [e["seq"] for e in events if e["payload"].get("code") == "api_error_401"]
            hops = [e for e in events if e["kind"] == "diagnostic" and e["payload"].get("fallback")]
            if case == "prehop":
                assert row["outcome"] == "completed" and row["fallback"] == "pi" and row["text"] == "ok"
                assert len(hops) == 1 and refused < hops[0]["seq"]
            else:
                assert row["outcome"] == "failed" and row["failure"]["code"] == "api_error_401"
                if case == "unknownhop":
                    assert not hops and "fallback" not in row
                else:
                    assert row["fallback"] == "codex" and not row.get("limited")
                    assert row.get("primary_held", False) == (case == "heldrefusal")
                    assert len(hops) == 1 and hops[0]["seq"] < refused
                    assert "running this turn on codex" in hops[0]["payload"]["text"]
            print("PASS sign-in fallback", case)
            continue
        if case in FAILURES:
            assert row["outcome"] == "failed" and not row.get("retryable"), case
            trace = (root / "fake" / (case + ".log")).read_text().splitlines()
            errors = [r["payload"] for r in events if r["kind"] == "error"]
            if case == "twospent":
                assert trace == ["codex", "pi"] and row["fallback"] == "pi" and row["limited"]
                assert [p["runtime"] for p in row["usage"]["segments"]] == ["codex", "pi"]
                assert row["usage"]["input_tokens"] == 5 and len(errors) == 2
            elif case == "preauth":
                assert trace == ["codex"] and len(errors) == 1
                assert errors[0]["code"] == row["failure"]["code"] == "api_error_401"
                assert row["failure"]["kind"] == "permission_error"
            else:
                hopped = case == "managed_hop"
                assert trace == (["pi", "codex"] if hopped else ["codex"])
                assert row.get("primary_limited", False) == row.get("limited", False) == hopped
                assert row["failure"]["code"] == "codex_requirements" and not row["failure"]["retryable"]
                assert "approval policy `Granular`" in row["text"] and "requirements.toml" in row["text"]
                assert "internal-field" not in json.dumps([row, errors])
            print("PASS provider refusal", case)
            continue
        if case in UNAVAILABLE:
            profile, runtime, problem = UNAVAILABLE[case]
            assert row["outcome"] == "failed" and row["last_seq"] == 0
            assert row["subscription_unavailable"] == dict(profile=profile, runtime=runtime, problem=problem)
            assert "profile_used" not in row and "usage" not in row
            print("PASS profile unavailable", case)
            continue
        assert row["outcome"] == ("failed" if case in ("failed", "legacy") else "completed"), case
        assert row["profile_used"] == "demo"
        usage = row["usage"]
        parts = usage["segments"]
        assert all(p["profile_used"] == "demo" for p in parts)
        assert parts[0]["billing"] == "subscription"
        assert parts[0]["runtime"] == parts[0]["harness"] == "codex"
        assert parts[0]["model"] == "base" and parts[0]["input_tokens"] == 3 and parts[0]["cached_tokens"] == 1
        local, = [r["data"] for r in map(json.loads, (state / (case + ".outbox")).read_text().splitlines())
                  if r["op"] == "completion"]
        saved[case] = local["thread_id"]
        if case in ("failed", "legacy"):
            assert row["limited"] and not row.get("fallback") and len(parts) == 1
            assert [e["kind"] for e in events] == ["status", "tokens", "error"]
            if case == "failed":
                assert row["failure"] == dict(kind="usage_limit", code="api_error_429", retryable=None, capacity=False)
            else:
                assert "failure" not in row
        elif case in ("initial", "primary", "final"):
            assert saved[case] == "original" and "fallback" not in row
            assert len(parts) == 1 and not row.get("primary_limited")
        else:
            assert row["fallback"] == "pi" and row["text"] == case, case
            assert row["primary_limited"] and not row.get("limited")
            assert len(parts) == 2 and parts[1]["harness"] == parts[1]["runtime"] == "pi"
            assert usage["billing"] == parts[1]["billing"] == "api"
            assert parts[1]["model"] == ("model-b" if case == "other" else "model-a")
            assert usage["input_tokens"] == 13 and usage["cached_tokens"] == 1 and usage["output_tokens"] == 2
            assert [e["kind"] for e in events] == ["status", "tokens", "error", "diagnostic", "status",
                                                   "tokens", "message", "message", "status"]
            assert events[3]["payload"]["fallback"] == "pi"
            assert events[2]["payload"]["kind"] == "turn_failed"
            fresh = case in ("first", "other", "compact")
            assert row["session"]["kind"] == ("new" if fresh else "resumed"), case
            assert row["session"]["why"] == ("fallback_side" if fresh else None), case
            assert row["notes"]["pipeline"] == ("given" if fresh else "held"), case
        print("PASS side session", case)
    assert saved["first"] == saved["again"] == saved["back"]
    assert saved["compact"] == saved["current"]
    assert len({saved[k] for k in ("initial", "first", "other", "compact")}) == 4
    with closing(sqlite3.connect(state / "runner.sqlite")) as db:
        kept = {r[0] for r in db.execute("SELECT thread FROM sessions WHERE bot='agent'")}
        assert kept == {"original", saved["other"], saved["current"]}


PAIRS = ("gone", "clear", "profile", "chat", "kept")
HOPS = [case + n for case in PAIRS for n in ("1", "2")]
CLAUDE = r'''
from pathlib import Path
import json, os, sys

def emit(**event):
    print(json.dumps(event), flush=True)

case = os.environ["TICO_FIXTURE_CASE"]
resumed = "--resume" in sys.argv
option = "--resume" if resumed else "--session-id"
session = sys.argv[sys.argv.index(option) + 1]
prompt = json.loads(sys.stdin.readline())["message"]["content"][0]["text"]
with Path(__file__).with_name(case + ".jsonl").open("a") as trace:
    print(json.dumps([session, resumed, "side session is resumed" in prompt,
                      "model fixture-side because pi hit its usage limit" in prompt, "Where this task stood" in prompt,
                      prompt.endswith("run-" + case), "message-" + case in prompt]), file=trace)
if case == "gone2" and resumed:
    emit(type="result", is_error=True, errors=["No conversation found with session ID: " + session])
    sys.exit(1)
emit(type="system", subtype="init", session_id=session)
emit(type="result", result="ok")
sys.stdin.read()
'''


class Hops(Handler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        if action == "claim" and len(hub.done) == hub.index and hub.index < len(HOPS):
            name = HOPS[hub.index]
            hub.index += 1
            case = name[:-1]
            config = dict(runtime="pi", harness="pi", model="primary", primary_held="2099-01-01T00:00:00Z",
                          fallback=dict(harness="claude", model="fixture-side"))
            job = dict(id=name, bot=case, run_session=True, lease_seconds=90, config=config,
                       message=dict(id=name, body="message-" + name, from_actor="human:fixture"),
                       conversation=dict(id="room", kind="chat"), run_header="run-" + name,
                       fixture_environment=dict(TICO_FIXTURE_CASE=name))
            if case != "chat":
                config.update(session="task")
                job.update(task=dict(id="work", title="Synthetic task", checkpoint="check"),
                           conversation=dict(id="room", kind="task"), session_epoch=int(name == "clear2"))
            if name == "profile2":
                job.update(profile="lab")
            return self.reply(dict(attempt=job))
        if action == "events":
            hub.batches.append(data)
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if action == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if action == "started":
            hub.starts.append((aid, data))
        if action == "complete":
            hub.done[aid] = data
        self.reply({})
        if len(hub.done) == len(HOPS):
            hub.end.set()


def hops(root, binary, hub):
    folder = root / "fake"
    folder.mkdir()
    (folder / "claude.py").write_text(CLAUDE)
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="held", keep_warm=False, capacity=1,
                  synthetic_accounts=True, profiles=dict(lab=dict(dir="profiles/lab")))
    (root / "runner.json").write_text(json.dumps(config))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(40), f"held attempt blocked at {hub.index}"
    finally:
        child.terminate()
        assert child.wait(timeout=10) == 0
    assert [aid for aid, _ in hub.starts] == HOPS
    for _, row in hub.starts:
        validate_start(row)
    for batch in hub.batches:
        validate_events(batch)
    first = {}
    for name in HOPS:
        row = hub.done[name]
        validate_completion(row)
        assert row["outcome"] == "completed" and row["fallback"] == "claude", "held outcome " + name
        resumed = name == "kept2"
        case = name[:-1]
        expected = dict(kind="resumed" if resumed else "new", why=None if resumed else "fallback_side", detail=None)
        assert row["session"] == expected, "held report " + name
        calls = [json.loads(line) for line in (folder / (name + ".jsonl")).read_text().splitlines()]
        assert len(calls) == (2 if name == "gone2" else 1), "held restart " + name
        if name.endswith("1"):
            first[case] = calls[0][0]
        elif name in ("gone2", "kept2"):
            assert calls[0][:3] == [first[case], True, True], "attempted resume " + name
        else:
            assert calls[0][0] != first[case], "new session " + name
        assert calls[-1][1:] == [resumed, resumed, True, case != "chat", True, True], "held prompt " + name
        if name.endswith("2"):
            print("PASS Claude held fallback", case)


if __name__ == "__main__":
    for handler, test in ((Handler, run), (Hops, hops)):
        with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), handler) as hub:
            hub.index, hub.done, hub.end = 0, {}, Event()
            hub.starts, hub.batches = [], []
            Thread(target=hub.serve_forever, daemon=True).start()
            try:
                test(Path(tmp), Path(sys.argv[1]).resolve(), hub)
            finally:
                hub.shutdown()
