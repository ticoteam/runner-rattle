"""Provider replay on one runner process at a time. Fixtures are data only.

No recordings, model output, child stderr or paths are printed by this test.
"""
from collections import deque
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

import replay_controls as controls


class Mismatch(Exception):
    pass


def check(ok, where):
    if not ok:
        raise Mismatch(where)


def compare(actual, expected, label):
    if controls.matches(expected, actual):
        return
    if isinstance(actual, list) and isinstance(expected, list):
        for i, (a, b) in enumerate(zip(actual, expected)):
            if not controls.matches(b, a):
                compare(a, b, f"{label}[{i}]")
        raise Mismatch(f"{label} count {len(actual)} expected {len(expected)}")
    if isinstance(actual, dict) and isinstance(expected, dict):
        for i, key in enumerate(expected):
            if key not in actual or not controls.matches(expected[key], actual[key]):
                # Never echo a dynamic tool or frame key into public logs.
                compare(actual.get(key), expected[key], f"{label} field #{i + 1}")
                raise Mismatch(f"{label} missing field #{i + 1}")
        raise Mismatch(f"{label} unexpected field")
    raise Mismatch(f"{label} value")


class Fake:
    """A synchronous fake CLI. Never invoke a child named by a spawn action."""

    def __init__(self, child, provider):
        self.child = child
        self.provider = provider
        self.frames = []
        self.events = []
        self.args = []
        self.closed = 0
        self.signals = []

    def send(self, op, *, expect_refusal=False, **fields):
        msg = json.dumps(dict(op=op, **fields), ensure_ascii=False)
        self.child.stdin.write(msg + "\n")
        self.child.stdin.flush()
        check(select.select([self.child.stdout], [], [], 15)[0], "no response")
        result = json.loads(self.child.stdout.readline())
        check(isinstance(result, list), "action array")
        for action in result:
            kind = action["op"]
            if kind == "event":
                self.events.append(action["frame"])
            elif kind == "late":
                check(self.provider == "antigravity", "late reply provider")
            elif kind == "error" and expect_refusal:
                check(bool(action.get("error")), "missing refusal reason")
            elif kind == "spawn":
                check(action["provider"] == self.provider, "spawn target")
                self.args.append(action["args"])
            elif kind == "close":
                self.closed += 1
            elif kind == "signal":
                self.signals.append(action["signal"])
            elif kind == "out":
                self.frames.append(action["frame"])
            else:
                raise Mismatch("unexpected host action")
        return result

    def incoming(self, frame):
        return self.send("in", frame=frame)

    def ack(self, method, **result):
        sent = self.frames[-1]
        compare(sent["method"], method, "RPC method")
        self.incoming({"id": sent["id"], "result": result})


@contextmanager
def fake(program, provider, **kwargs):
    with TemporaryDirectory() as work:
        child = subprocess.Popen(
            [program, "--provider"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=work, encoding="utf-8",
            env={"HOME": work, "LANG": "C.UTF-8"},
        )
        try:
            host = Fake(child, provider)
            host.folder = Path(work)
            host.send("open", provider=provider, thread_id=kwargs.pop("thread_id", str(uuid4())), home=kwargs.pop("home", work),
                      cwd=kwargs.pop("cwd", work), **kwargs)
            yield host
            child.stdin.close()
            check(child.wait(timeout=5) == 0, "provider process exit")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            child.stdin.close()
            child.stdout.close()


def wire(provider, frames):
    # Only the runner-generated fields listed in REPLAY.md are variable.
    normalized = []
    for original in frames:
        frame = original.copy()
        if provider == "claude":
            if frame["type"] == "user":
                check(frame.pop("uuid"), "missing message uuid")
            elif frame["type"] == "control_request":
                check(frame.pop("request_id"), "missing control id")
        if provider == "codex" and frame["method"] in ("thread/start", "thread/resume"):
            params = frame["params"].copy()
            params.pop("config")
            params.pop("cwd")
            frame["params"] = params
        normalized.append(frame)
    return normalized


def recording(case):
    plan = json.loads((case / "input.json").read_text())
    expected = json.loads((case / "output.json").read_text())
    rows = [json.loads(line) for line in (case / "transcript.ndjson").read_text().splitlines()]
    return plan, expected, rows


def replay(program, case):
    play(program, *recording(case), (case / "transcript.ndjson").read_text())


def strict_replay(program, case):
    play(program, *recording(case), (case / "transcript.ndjson").read_text(), strict=True)


def play(program, plan, expected, rows, transcript, strict=False):
    """Strict also holds each recorded write to its place and JSON types, and
    returns the runner's own message ids to it, as the pinned fake CLI does."""
    provider = plan["harness"]
    writes = [row["frame"] for row in rows if row["dir"] == "out"]
    # Supply the recorded workspace as inert protocol data. Do not relax the
    # comparison of turn/start.cwd, even though hosts/replay.rs also masks it.
    cwd = next((f["params"]["cwd"] for f in writes if f.get("method") == "thread/start"), "")
    turns = []
    after = []
    events = after
    actions = deque()
    written = 0
    ids = {}
    echoed = set()
    with fake(program, provider, cwd=cwd) as host:
        for row in rows:
            direction = row["dir"]
            if strict and direction == "out":
                where = f"outgoing[{written}]"
                check(written < len(host.frames), where + " not sent")
                sent = host.frames[written]
                check(controls.matches(controls.masked(provider, row["frame"]), sent), where + " differs")
                if "uuid" in row["frame"]:
                    ids[row["frame"]["uuid"]] = sent["uuid"]
                written += 1
            elif direction == "in" and ids:
                text = json.dumps(row)
                for old, new in ids.items():
                    text = text.replace(old, new)
                row = json.loads(text)
                if row.get("frame", {}).get("isReplay"):
                    echoed.add(row["frame"]["uuid"])
            if direction == "spawn":
                check(not actions, "unfired action")
                turn = plan["turns"][len(turns)]
                actions = deque(turn["actions"])
                events = []
                turns.append(events)
                host.send("turn", prompt=turn["prompt"], uuid=str(uuid4()))
            elif direction == "in":
                host.send("in", **{k: row[k] for k in ("line", "frame") if k in row})
            elif direction == "close" and provider == "codex":
                host.send("close")
            elif direction == "signal" and not host.signals:
                host.send("timeout")
            elif direction == "exit":
                host.send("exit", code=row["code"], stderr=row["stderr"])
            batch, host.events = host.events, []
            for e in batch:
                # Same filtering as hosts/replay.rs, Pace::Replay.
                # The pin does not expect a confirmation once a process ended.
                if ("stderr_tail" in e or "failed_tool" in e or e.get("process_exit")
                        or e.get("kind") == "thread_confirmed" and not (strict and events is after)):
                    continue
                for field in ("turn_id", "thread_id"):
                    if provider == "claude":
                        e.pop(field, None)
                    elif isinstance(e.get(field), str) and json.dumps(e[field]) not in transcript:
                        e[field] = "<runner>"
                events.append(e)
                while actions and len(events) >= actions[0]["after_events"]:
                    action = actions.popleft()
                    kind = "steer" if "steer" in action else "interrupt"
                    host.send(kind, prompt=action.get("steer", ""), uuid=str(uuid4()))
                    events.append({"act": kind, "ok": True})
            if direction == "exit":
                events = after
        check(not actions, "unfired action")
        compare(len(host.args), sum(r["dir"] == "spawn" for r in rows), "processes")
        compare(host.closed, sum(r["dir"] == "close" for r in rows), "closes")
        compare(host.signals, [r["signal"] for r in rows if r["dir"] == "signal"], "signals")
        compare(wire(provider, host.frames), wire(provider, writes), "outgoing")
        compare({"turns": turns, "after": after}, expected, "events")
        check(set(ids.values()) <= echoed, "message echo")


def replay_rules(_program, _case):
    compare(controls.matcher_faults(), [], "matcher controls")
    compare(controls.fixture_faults(), [], "fixture controls")
    for changed in (True, 1.0):
        try:
            compare({"events": [{"count": changed}]}, {"events": [{"count": 1}]}, "events")
        except Mismatch as error:
            check(str(error).endswith(" value"), "number mismatch location")
        else:
            raise Mismatch("retyped event number accepted")


def replay_fixture(_program, case):
    # Read only. Recording needs a login and is never run here.
    plan, expected, rows = recording(case)
    compare(plan["harness"], case.parent.parent.name, "fixture harness")
    check(plan["source"].get("real") is True, "fixture source")
    problem = controls.defect(plan, expected, rows)
    check(problem is None, f"fixture {problem}")


def replay_altered(program, data):
    case, kind, strict = data
    plan, expected, rows = recording(case)
    provider = plan["harness"]
    if kind == "fresh":
        controls.refresh(provider, rows)
    else:
        where = controls.alter(kind, provider, expected, rows)
    transcript = "\n".join(json.dumps(row) for row in rows)
    try:
        play(program, plan, expected, rows, transcript, strict)
    except Mismatch as error:
        check(kind != "fresh", "fresh values refused")
        check(str(error).startswith(where), "refused by another comparison")
    else:
        check(kind == "fresh", "altered recording accepted")


def live_frames(program, provider, resume):
    """One independent session, and the ids this harness gave the runner."""
    ids = [str(uuid4()) for _ in range(3)]
    setup = dict(cwd="/tmp/replay/work", session_id="saved" if resume else "") if provider == "codex" else {}
    with fake(program, provider, **setup) as host:
        host.send("turn", prompt='first "quoted"\nline \u2602', uuid=ids[0])
        if provider == "codex":
            host.ack("initialize")
            host.ack("thread/resume" if resume else "thread/start", thread=dict(id="saved"))
            host.ack("turn/start", turn=dict(id="active"))
        else:
            host.send("steer", prompt="follow", uuid=ids[1])
        host.send("interrupt", uuid=ids[2])
        return host.frames, ids


def replay_frames(program, case):
    provider, _, mode = case.partition("/")
    recorded, first = live_frames(program, provider, mode == "resume")
    frames, second = live_frames(program, provider, mode == "resume")
    compare(len(frames), len(recorded), "independent frame count")
    rules = [controls.masked(provider, frame) for frame in recorded]
    variable = [(f.get("method", f.get("type")), controls.wildcards(rule)) for f, rule in zip(recorded, rules)
                if controls.wildcards(rule)]
    if provider == "claude":
        compare(variable, [("user", ["uuid"]), ("user", ["uuid"]), ("control_request", ["request_id"])],
                "variable fields")
        for session, ids in ((recorded, first), (frames, second)):
            compare([f.get("uuid", f.get("request_id")) for f in session], ids, "chosen ids")
        check(not any(controls.matches(a, b) for a, b in zip(recorded, frames)), "ids match without a wildcard")
    else:
        compare(variable, [("thread/" + mode, ["params.config", "params.cwd"])], "variable fields")
        compare([f["method"] for f in frames],
                ["initialize", "initialized", "thread/" + mode, "turn/start", "turn/interrupt"], "live methods")
    for n, (rule, frame) in enumerate(zip(rules, frames)):
        check(controls.matches(rule, frame), f"independent frame {n}")
        for k, edit in enumerate(controls.refused_edits(rule, frame)):
            check(not controls.matches(rule, edit), f"frame {n} accepted edit {k}")
        for k, edit in enumerate(controls.accepted_edits(rule, frame)):
            check(controls.matches(rule, edit), f"frame {n} refused fresh value {k}")


def legacy(program, path):
    provider = path.parent.name
    expected = json.loads(path.with_suffix(".expected.json").read_text())
    # Legacy snapshots predate shell recovery labels and Claude warm state.
    # Mirror the additions in the pinned hosts' fixture tests.
    for e in expected:
        if provider == "codex" and e.get("tool") == "shell":
            e.update(outside_actions=[], reads_only=e["item_id"] != "c3")
        if provider == "claude":
            if e.get("tool") == "Bash" and e["status"] == "started":
                e.update(outside_actions=[], reads_only=e["summary"] in ("cat", "wc"))
            if e["kind"] == "status" and e["state"] == "active":
                e.update(warm=False, warm_miss="not_reused")
    now = 1800000000
    with fake(program, provider, now=now) as host:
        host.send("turn", prompt="hello")
        if provider == "antigravity":
            host.ack("initialize")
            host.ack("authenticate")
            host.ack("session/new", sessionId="fixture")
            prompt_id = host.frames[-1]["id"]
        for line in path.read_text().splitlines():
            if provider == "antigravity":
                line = line.replace("@ID@", str(prompt_id)).replace("@SID@", "fixture")
            try:
                frame = json.loads(line)
            except json.JSONDecodeError:
                host.send("in", line=line)
            else:
                host.incoming(frame)
        if provider == "claude":
            host.send("exit", code=0)
        elif provider == "pi":
            host.incoming({"type": "agent_settled"})
        elif provider == "antigravity":
            if path.stem in ("turn", "question"):
                # The fixture's pending command never sends its completion.
                host.send("tick", elapsed_ms=1800000)
            if path.stem == "junk":
                host.send("exit", code=1, stderr=path.with_suffix(".stderr").read_text())
            if path.stem == "quota":
                failed = next(e for e in host.events if e["kind"] == "turn_failed")
                reset = datetime.fromisoformat(failed.pop("resets_at"))
                compare(reset.timestamp(), float(now + 3600), "quota reset")
            if path.stem in ("turn", "question"):
                answers = [f["result"]["outcome"] for f in host.frames if "result" in f]
                want = [{"outcome": "selected", "optionId": "allow" if path.stem == "turn" else "once"}]
                if path.stem == "question":
                    want.append({"outcome": "cancelled"})
                compare(answers, want, "permission responses")
        compare(host.events, expected, "events")


def shell_events(program, data):
    # All commands stay inert. Only a protocol frame is constructed.
    provider, path = data
    rows = json.loads(path.read_text())
    compare(len(rows), 29, "shell corpus")
    with fake(program, provider, thread_id="th") as host:
        host.send("turn", prompt="demo")
        if provider == "codex":
            host.ack("initialize")
            host.ack("thread/start", thread=dict(id="th"))
            host.ack("turn/start", turn=dict(id="tu"))
        for n, row in enumerate(rows):
            key = f"tool-{n+1}"
            expected = dict(row[provider], item_id=key)
            pos = len(host.events)
            if provider == "codex":
                block = dict(id=key, type="commandExecution", command=row["command"])
                host.incoming(dict(method="item/started", params=dict(threadId="th", turnId="tu", item=block)))
            else:
                block = dict(id=key, type="tool_use", name="Bash", input=dict(command=row["command"]))
                host.incoming(dict(type="assistant", message=dict(id=key, content=[block])))
                # Session and turn association happen outside this adapter.
                expected.pop("thread_id")
                expected.pop("turn_id")
            compare(host.events[pos:], [expected], "recovery event " + str(n))
        check("synthetic-private-marker" not in json.dumps(host.events), "private arguments")


def session(program, provider):
    with fake(program, provider, keep=True, redact_values=["synthetic-mask-value"]) as host:
        host.send("turn", prompt="first")
        if provider == "pi":
            compare(host.frames[0]["type"], "prompt", "pi prompt")
            host.incoming({"type": "message_update", "assistantMessageEvent":
                          {"type": "text_delta", "delta": "synthetic-mask-value"}})
            compare(host.events[-1]["text"], "••••", "event masking")
            host.send("steer", prompt="follow")
            key = host.frames[-1]["id"]
            compare(host.frames[-1], {"type": "steer", "id": key, "message": "follow"}, "pi steer")
            host.incoming(dict(type="response", command="steer", id=key, success=True))
            host.incoming({"type": "agent_end"})
            check(len(host.events) == 2, "premature completion")
            host.incoming({"type": "agent_settled"})
        elif provider == "antigravity":
            host.ack("initialize")
            host.ack("authenticate")
            host.ack("session/new", sessionId="saved")
            host.ack("session/prompt", stopReason="end_turn")
        elif provider == "claude":
            host.incoming({"type": "system", "subtype": "init", "session_id": "saved"})
            host.incoming({"type": "result", "result": "ok", "is_error": False})
        else:
            host.ack("initialize")
            host.ack("thread/start", thread={"id": "saved"})
            host.ack("turn/start", turn={"id": "first"})
            for method in ("turn/started", "turn/completed", "turn/completed"):
                host.incoming({"method": method, "params": {"threadId": "saved",
                              "turn": {"id": "first", "status": "completed"}}})
        compare(sum(e["kind"] == "turn_completed" for e in host.events), 1, "terminal count")
        host.send("turn", prompt="second", effort="high" if provider == "pi" else "")
        compare(len(host.args), 1, "warm process count")
        count = len(host.events)
        if provider == "pi":
            compare(host.frames[-2], {"type": "set_thinking_level", "level": "high"}, "pi effort")
            host.send("in", turn_number=1, frame={"type": "agent_settled"})
        if provider == "claude":
            check(host.events[-1]["warm"], "warm Claude")
            host.incoming({"type": "result", "session_id": "unrelated", "result": "wrong"})
        if provider == "codex":
            compare(host.frames[-1]["params"]["threadId"], "saved", "codex thread")
            host.incoming({"method": "turn/completed", "params": {"threadId": "saved",
                          "turn": {"id": "first", "status": "completed"}}})
            host.ack("turn/start", turn={"id": "second"})
            host.incoming({"method": "item/agentMessage/delta", "params": {
                "threadId": "saved", "turnId": "first", "delta": "wrong"}})
        if provider == "antigravity":
            compare(host.frames[-1]["params"]["sessionId"], "saved", "ACP session")
            host.incoming({"id": host.frames[-2]["id"], "result": {"stopReason": "end_turn"}})
        compare(len(host.events), count, "stale response")
        host.send("interrupt")
        if provider == "pi":
            clear = host.frames[-1]
            compare(clear["type"], "clear_queue", "clear before abort")
            host.incoming(dict(type="response", id=clear["id"], command="clear_queue", success=True,
                          data=dict(steering=["pending synthetic-mask-value"], followUp=["next"])))
            compare(host.events[-1], dict(kind="diagnostic",
                    text="Stop cleared 2 queued messages the agent had not read:\n\npending ••••\n\nnext"),
                    "Pi queue diagnostic")
        last = host.frames[-1]
        actual = last.get("method", last.get("type"))
        compare(actual, {"pi": "abort", "claude": "control_request", "codex": "turn/interrupt",
                         "antigravity": "session/cancel"}[provider], "interrupt")
        host.send("timeout")
        host.send("timeout")
        compare(host.signals, ["TERM"], "single fallback termination")


def codex_retry(program, case):
    with fake(program, "codex") as host:
        host.send("turn", prompt="sample")
        host.ack("initialize")
        host.ack("thread/start", thread={"id": "main"})
        host.ack("turn/start", turn={"id": "active"})
        host.incoming(dict(method="turn/started", params=dict(threadId="main", turn=dict(id="active"))))

        def send(ms, method, **params):
            host.send("in", elapsed_ms=ms, frame=dict(method=method,
                      params=dict(threadId="main", turnId="active", **params)))

        if case == "capacity":
            send(0, "error", error=dict(message="Busy", codexErrorInfo="serverOverloaded"))
            compare(host.events[-1]["error"], "Busy (overloaded)", case)
            check(host.events[-1]["limit"], "capacity treated as usage")
            return
        if case == "quota":
            send(0, "error", error=dict(message="Too many requests", codexErrorInfo="rateLimitExceeded"))
            check(host.events[-1]["limit"] and host.events[-1]["class"] == "usage_limit" and
                  host.events[-1]["code"] == "api_error_429", "quota fields")
            return
        retry = dict(message="Reconnecting", codexErrorInfo={"responseStreamDisconnected": {}})
        send(100, "error", willRetry=True, error=retry)
        send(200, "item/started", item=dict(type="subAgentActivity", id="sa", agentThreadId="child"))
        if case == "recovery":
            send(300000, "item/agentMessage/delta", delta="ok")
            compare(host.send("tick", elapsed_ms=700000), [], "recovered")
            first = 700100
        else:
            first = 100
        refused = dict(message="Reconnecting", additionalDetails="workspace routing discovery unauthorized (401)")
        send(first + 500000 if first == 100 else first, "error", willRetry=True, error=refused)
        check(host.events[-1]["kind"] == "error" and "code" not in host.events[-1], "retry classification")
        compare(host.send("tick", elapsed_ms=first + 599999), [], "early timeout")
        host.send("tick", elapsed_ms=first + 600000)
        check(host.events[-1]["kind"] == "turn_failed" and host.events[-1]["code"] == "api_error_401",
              "stalled retry classification")
        compare(host.frames[-1]["method"], "turn/interrupt", "interrupt on stalled retry")
        compare(host.signals, ["TERM"], "release stalled process")
        compare(host.send("tick", elapsed_ms=first + 700000), [], "repeated timeout")


def pi_controls(program, case):
    with fake(program, "pi") as host:
        host.send("turn", prompt="/compact" if case == "compact" else "start")
        if case == "compact":
            host.incoming(dict(type="agent_settled"))
            compare(len(host.events), 1, "manual compaction still pending")
            host.incoming(dict(type="compaction_end", reason="manual", result=dict(
                estimatedTokensAfter=8, usage=dict(input=5, output=3))))
            terminal = [event for event in host.events if event["kind"] == "turn_completed"]
            compare([e["compacted"] for e in terminal], [True], "manual compaction")
            compare(host.events[-3]["total"], 8, "compaction usage")
        elif case == "automatic":
            for success in (True, False):
                if not success:
                    host.send("turn", prompt="second")
                if success:
                    host.incoming(dict(type="compaction_end", reason="threshold", result=dict(tokensBefore=180000)))
                host.incoming(dict(type="compaction_end", reason="threshold", aborted=True))
                host.incoming(dict(type="compaction_end", reason="overflow", errorMessage="Summary failed"))
                host.incoming(dict(type="agent_settled"))
            terminal = [e for e in host.events if e["kind"] == "turn_completed"]
            compare([e.get("compacted") for e in terminal], [True, None], "automatic compaction recorded once")
            compare([e["status"] for e in terminal], ["completed", "completed"], "compaction failure is advisory")
        elif case == "clear_timeout":
            host.send("interrupt", elapsed_ms=300)
            compare(host.send("tick", elapsed_ms=2299), [], "early abort")
            host.send("tick", elapsed_ms=2300)
            compare(host.frames[-1], dict(type="abort"), "abort grace")
            compare(host.send("tick", elapsed_ms=2400), [], "second abort")
        else:
            host.incoming(dict(type="queue_update", steering=["one", ""], followUp=["two"]))
            host.incoming(dict(type="agent_settled"))
            compare([f["type"] for f in host.frames], ["prompt", "clear_queue", "prompt"], "continue queue")
            compare(host.frames[-1]["message"], "one\n\ntwo", "queue order")
            host.incoming(dict(type="agent_settled"))
            compare(sum(e["kind"] == "turn_completed" for e in host.events), 1, "one completion")


def acp_steer(program, version):
    with fake(program, "antigravity") as host:
        host.send("turn", prompt="start")
        host.ack("initialize", agentInfo=dict(version=version))
        host.ack("authenticate")
        host.ack("session/new", sessionId="saved")
        first = host.frames[-1]["id"]
        if version == "1.4.9":
            try:
                host.send("steer", prompt="unavailable")
            except Mismatch as e:
                compare(str(e), "unexpected host action", "earlier version rejection")
            else:
                raise Mismatch("steer accepted on earlier version")
            compare(first, host.frames[-1]["id"], "earlier version wrote a steer")
            return
        host.send("steer", prompt="continue")
        second = host.frames[-1]["id"]
        check(first < second, "ACP prompt id")
        host.incoming(dict(id=second, result=dict(stopReason="end_turn", usage=dict(
            inputTokens=4, outputTokens=3, cachedReadTokens=1))))
        compare(host.incoming(dict(id=second, error=dict(message="stale"))), [], "duplicate result")
        host.incoming(dict(id=first, result=dict(stopReason="cancelled", usage=dict(
            inputTokens=2, outputTokens=1, cachedReadTokens=2))))
        compare((host.events[-3]["input"], host.events[-3]["output"], host.events[-3]["cached"]),
                (9, 4, 3), "ACP summed usage")
        compare(host.events[-2]["status"], "completed", "latest ACP prompt wins")


def native_goals(program, provider):
    with fake(program, provider, keep=True, compact_at="12345", effort="high") as host:
        row = dict(action="task", objective="ship")
        host.send("turn", prompt="project prompt", goal=row)
        if provider == "claude":
            compare([f["message"]["content"][0]["text"] for f in host.frames],
                    ["/goal ship", "project prompt"], "Claude task goal order")
            check(host.frames[0]["uuid"] != host.frames[1]["uuid"], "Claude duplicate input")
            ids = {frame["uuid"] for frame in host.frames}
            check(all(str(UUID(key)) == key and UUID(key).version == 4 for key in ids), "Claude UUID format")
            with fake(program, provider) as other:
                other.send("turn", prompt="project prompt", goal=row)
                check(len(other.frames) == 2 and ids.isdisjoint(f["uuid"] for f in other.frames),
                      "Claude id reused across processes")
            for status in (dict(met=False), dict(failed=True), dict(sentinel=True, met=True)):
                host.incoming(dict(type="attachment", attachment=dict(type="goal_status", **status)))
            compare([e["status"] for e in host.events if e["kind"] == "goal"],
                    ["active", "stopped", "cleared"], "Claude goal statuses")
            return
        host.ack("initialize")
        settings = host.frames[-1]["params"]["config"]
        compare(settings["model_auto_compact_token_limit"], 12345, "compaction threshold")
        compare(settings["model_reasoning_effort"], "high", "resume effort")
        host.ack("thread/start", thread=dict(id="demo"))
        compare(host.frames[-1]["params"], dict(threadId="demo", status="active", objective="ship"),
                "Codex task goal")
        host.ack("thread/goal/set", goal=dict(status="active"))
        compare(host.frames[-1]["params"]["input"][0]["text"], "project prompt", "task prompt")
        host.ack("turn/start", turn=dict(id="first"))
        for count in (10, 14, 14, 2):
            tokens = dict(inputTokens=count, outputTokens=1, totalTokens=count + 1)
            host.incoming(dict(method="thread/tokenUsage/updated", params=dict(
                threadId="demo", turnId="first", tokenUsage=dict(total=tokens, last=dict(inputTokens=3)))))
        compare([e["usage"]["input"] for e in host.events if e["kind"] == "tokens"],
                [3, 4, 0, 0], "Codex request increments")
        host.incoming(dict(method="turn/completed", params=dict(threadId="demo", turn=dict(id="first"))))
        host.send("turn", prompt="none", goal=dict(action="pause"))
        compare(host.frames[-1]["params"], dict(threadId="demo", status="paused"), "pause request")
        host.incoming(dict(id=host.frames[-1]["id"], error=dict(message="unsupported")))
        host.ack("thread/goal/clear")
        compare(host.events[-1]["kind"], "turn_completed", "clear fallback")


def claude_goal_log(program, case):
    with fake(program, "claude", supervised=True, keep=True, synthetic_goal_log=True, thread_id="sample") as host:
        log = host.folder / "fixture-goal-sample.ndjson"

        def line(name, side=False):
            return (json.dumps(dict(type="goal_status", uuid=name, isSidechain=side)) + "\n").encode()

        def append(data):
            with log.open("ab") as f:
                f.write(data)
            log.chmod(0o600)

        def scan(t, expected):
            host.send("tick", elapsed_ms=t)
            compare([e["record"] for e in host.events if e["kind"] == "goal"], expected,
                    "incremental transcript")

        if case == "prior":
            append(line("prior"))
        host.send("turn", prompt="demo", goal=dict(action="continue", goal_id="case"))
        scan(0, [])
        if case == "symlink":
            other = host.folder / "other"
            other.write_bytes(line("linked"))
            other.chmod(0o600)
            log.symlink_to(other)
            scan(500, [])
            return
        if case == "oversize":
            append(b"x" * 262144 + line("suffix") + line("next"))
            scan(500, [])
            scan(1000, ["next"])
            return
        if case == "prior":
            log.write_bytes(b"")
            scan(500, [])
            append(line("first"))
            scan(1000, ["first"])
            return
        append(line("side", True) + b"not json\n" + line("a") + line("b")[:13])
        scan(500, ["a"])
        scan(1000, ["a"])
        append(line("b")[13:] + line("c")[:4])
        scan(1500, ["a", "b"])
        append(line("c")[4:])
        host.incoming(dict(type="result", result="done"))
        scan(2000, ["a", "b", "c"])
        check(any(e["kind"] == "turn_completed" for e in host.events), "final transcript read")


def claude_held(program, case):
    with fake(program, "claude", keep=True) as host:
        host.send("turn", prompt="begin")
        task = dict(task_type="local_agent", task_id="a")
        if case in ("ambient", "awaited"):
            task[case] = True
        state = dict(type="system", subtype="background_tasks_changed")
        host.incoming(dict(state, tasks=[task]))
        host.incoming(dict(type="result", result="one"))
        if case not in ("ambient", "awaited"):
            check(not any(e["kind"] == "turn_completed" for e in host.events), "background hold")
            if case == "follow":
                host.send("steer", prompt="question")
                compare(host.frames[-1]["priority"], "next", "followup during hold")
                host.incoming(dict(type="user", isReplay=True, uuid=host.frames[-1]["uuid"]))
                host.incoming(dict(type="result", result="two"))
            host.incoming(dict(state, tasks=[]))
        compare([e["text"] for e in host.events if e["kind"] == "message" and e.get("final")],
                ["two" if case == "follow" else "one"], "settled answer")
        compare(sum(e["kind"] == "turn_completed" for e in host.events), 1, "exactly one settlement")


def claude_steer(program, case):
    with fake(program, "claude", keep=True) as host:
        host.send("turn", prompt="main")

        def start(key, name, parent=None, **inputs):
            block = dict(type="tool_use", id=key, name=name, input=inputs)
            host.incoming(dict(type="assistant", parent_tool_use_id=parent, message=dict(content=[block])))

        def done(key, launch=False):
            msg = dict(type="user", message=dict(content=[dict(type="tool_result", tool_use_id=key)]))
            if launch:
                msg["tool_use_result"] = dict(status="async_launched")
            host.incoming(msg)

        start("z", "Agent")
        start("a", "Task")
        start("shell", "Bash")
        start("nested", "Agent", "z")
        start("already", "Agent", run_in_background=True)
        start("past", "Agent")
        done("past")
        host.incoming(dict(type="system", subtype="task_started", task_id="child", tool_use_id="z"))
        host.send("steer", prompt="follow")
        moves = [f["request"]["tool_use_id"] for f in host.frames if f["type"] == "control_request"]
        compare(moves, ["a", "z"], "top-level agents only")
        compare(host.frames[-1]["priority"], "next", "steer last")
        host.incoming(dict(type="user", isReplay=True, uuid=host.frames[-1]["uuid"]))
        if case == "launch_first":
            done("z", True)
        host.incoming(dict(type="system", subtype="task_updated", task_id="child", patch=dict(is_backgrounded=True)))
        if case != "launch_first":
            done("z", case != "plain")
        host.incoming(dict(type="system", subtype="task_notification", tool_use_id="already", status="completed"))
        host.incoming(dict(type="result", result="ok"))
        check(not any(e["kind"] == "turn_completed" for e in host.events), "agent ended too soon")
        end = dict(type="system", subtype="task_notification", task_id="child", status="failed")
        if case != "task_id":
            end["tool_use_id"] = "z"
        host.incoming(end)
        rows = [e for e in host.events if e.get("item_id") == "z" and e["kind"] == "tool"]
        compare([e["status"] for e in rows], ["started", "backgrounded", "failed"], "agent status")
        compare(rows[-1]["subagent"]["status"], "failed", "failed background task")
        check(any(e["kind"] == "turn_completed" for e in host.events), "held after notification")


def goal_clear(program, case):
    with fake(program, "codex") as host:
        host.send("turn", prompt="demo", goal=dict(action="continue", expected="objective"))
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="demo"))
        host.ack("turn/start", turn=dict(id="first"))
        host.incoming(dict(method="turn/started", params=dict(threadId="demo", turn=dict(id="first"))))
        clear = dict(method="thread/goal/cleared", params=dict(threadId="demo"))
        if case == "interrupted":
            host.send("interrupt")
        host.incoming(clear)
        if case == "interrupted":
            check(not any(f.get("method") == "thread/goal/get" for f in host.frames), "query after interruption")
            return
        check(not any(e["kind"] == "goal" for e in host.events), "unverified clear")
        request = host.frames[-1]
        compare(request["method"], "thread/goal/get", "verify native goal")
        compare(request["params"], dict(threadId="demo"), "goal scope")
        compare(host.incoming(clear), [], "duplicate clear")
        goal = dict(objective="objective", status=case)
        if case == "changed":
            goal = dict(objective="another task", status="active")
        if case == "absent":
            goal = None
        if case == "race":
            host.incoming(dict(method="thread/goal/updated", params=dict(
                threadId="demo", goal=dict(objective="objective", status="complete"))))
            goal = None
        if case == "timeout":
            host.send("tick", elapsed_ms=120000)
        elif case == "error":
            host.incoming(dict(id=request["id"], error=dict(message="fixture error")))
        else:
            host.ack("thread/goal/get", goal=goal)
        if case in ("timeout", "error", "unknown"):
            compare(host.events[-1]["kind"], "turn_failed", "failed verification")
            return
        statuses = [e["status"] for e in host.events if e["kind"] == "goal"]
        compare(statuses, [{"active": "active", "blocked": "paused", "changed": "stopped",
                            "absent": "cleared", "race": "met", "usageLimited": "stopped"}[case]],
                "reconciled native status")


def native_controls(program, case):
    if case in ("antigravity", "pi"):
        with fake(program, case) as host:
            host.send("turn", prompt="not sent", goal=dict(action="set", objective="demo"))
            check(not host.frames and not host.args, "unsupported goal spawned")
            compare(host.events[0]["kind"], "turn_failed", "unsupported goal")
            host.send("turn", prompt="task prompt", goal=dict(action="task", objective="demo"))
            check(len(host.args) == 1, "ordinary task omitted")
        return
    if case == "pi_command":
        with fake(program, "pi") as host:
            host.send("turn", prompt=" /compact  ", command=True)
            compare(host.frames[-1]["type"], "compact", "Pi native compact")
        return
    commands = {"custom": "/review only staged files", "compact": " /compact keep notes ",
                "ordinary": "/review", "unknown": "/model test"}
    with fake(program, "codex") as host:
        if case in ("unsupported", "managed", "other_refusal"):
            host.send("turn", prompt="ordinary task", goal=dict(action="task", objective="demo"))
        else:
            host.send("turn", prompt=commands.get(case, "/review"), command=case != "ordinary")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="demo"))
        frame = host.frames[-1]
        if case in ("unsupported", "managed", "other_refusal"):
            compare(frame["method"], "thread/goal/set", "task objective")
            error = "unsupported operation" if case == "unsupported" else (
                "invalid value for `sandbox_mode`: `WorkspaceWrite { roots: [marker] }` is not in the allowed set [ReadOnly]")
            if case == "other_refusal":
                error = "goal mode unavailable for the selected model"
            host.incoming(dict(id=frame["id"], error=dict(message=error)))
            if case == "managed":
                check(not any(r["method"] == "turn/start" for r in host.frames), "policy retried")
                compare(host.events[-1]["code"], "codex_requirements", "managed task refusal")
            else:
                compare(host.frames[-1]["method"], "turn/start", "unsupported goal fallback")
                compare(host.frames[-1]["params"]["input"][0]["text"], "ordinary task", "task body")
            return
        if case in ("ordinary", "unknown"):
            compare(frame["method"], "turn/start", "ordinary command text")
            compare(frame["params"]["input"][0]["text"], commands[case], "prompt unchanged")
            return
        if case == "compact":
            host.ack("thread/compact/start")
            compare(host.events[-1]["kind"], "turn_completed", "command waits only for RPC")
            return
        target = dict(type="custom", instructions="only staged files") if case == "custom" else dict(
            type="uncommittedChanges")
        compare(frame["params"], dict(threadId="demo", target=target), "review target")
        host.ack("review/start", turn={} if case == "missing" else dict(id="review"))
        if case == "missing":
            compare(host.events[-1]["kind"], "turn_failed", "review without id")
            return
        host.incoming(dict(method="turn/completed", params=dict(
            threadId="demo", turn=dict(id="review", status="completed"))))
        compare(host.events[-1]["kind"], "turn_completed", "review completion")


def skill_root(program, provider):
    stage = "state-test/skill-sessions/bot-sample"
    with fake(program, provider, skills_dir=stage) as host:
        host.send("turn", prompt="work")
        if provider == "codex":
            host.ack("initialize")
            req = host.frames[-1]
            compare(req["method"], "skills/extraRoots/set", "Codex extra root")
            compare(req["params"], dict(extraRoots=[stage + "/.claude/skills"]), "Codex skills")
            host.incoming(dict(id=req["id"], error=dict(message="unsupported")))
            compare(host.frames[-1]["method"], "thread/start", "unsupported extra roots")
        elif provider == "antigravity":
            host.ack("initialize", agentCapabilities=dict(sessionCapabilities=dict(additionalDirectories={})))
            host.ack("authenticate")
            compare(host.frames[-1]["params"]["additionalDirectories"], [stage], "ACP skills")
        else:
            args = host.args[0]
            key = "--skill" if provider == "pi" else "--add-dir"
            path = stage + "/.claude/skills" if provider == "pi" else stage
            compare(args[args.index(key) + 1], path, "skill path")


def codex_terminals(program, case):
    with fake(program, "codex") as host:
        host.send("turn", prompt="one")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="t"))
        host.ack("turn/start", turn=dict(id="a"))
        def item(key, pid="", ended=False):
            spec = dict(type="commandExecution", id=key, command="demo synthetic-marker")
            if pid:
                spec["processId"] = pid
            action = "item/completed" if ended else "item/started"
            host.incoming(dict(method=action, params=dict(threadId="t", turnId="a", item=spec)))
        item("one")
        item("one", "known")
        item("two")
        compare([e["item_id"] for e in host.events if e["kind"] == "tool"], ["one", "two"], "one start per item")
        if case == "settled":
            item("one", ended=True)
            item("two", ended=True)
        pos = len(host.events)
        if case == "failed":
            host.incoming(dict(method="error", params=dict(threadId="t", turnId="a", error=dict(message="declined"))))
        else:
            host.incoming(dict(method="turn/completed", params=dict(threadId="t", turn=dict(id="a", status="completed"))))
        expected = "turn_failed" if case == "failed" else "turn_completed"
        if case == "settled":
            compare(host.frames[-1]["method"], "turn/start", "no extra RPC")
            compare(host.events[-1]["kind"], expected, "already settled")
            return
        request = host.frames[-1]
        method = "thread/backgroundTerminals/list"
        compare(request["method"], method, "terminal list")
        compare(request["params"], dict(threadId="t"), "owner thread")
        compare(host.events[pos:], [], "hold terminal event")
        host.send("turn", prompt="blocked", expect_refusal=True)
        closed = []
        if case == "timeout":
            compare(host.send("tick", elapsed_ms=9999), [], "full wait")
            host.send("tick", elapsed_ms=10000)
        elif case == "exit":
            host.send("exit", code=7)
        elif case == "refused":
            host.incoming(dict(id=request["id"], error=dict(message="not supported")))
        elif case == "malformed":
            host.ack(method, data=[{}])
        elif case in ("paged", "loop"):
            host.ack(method, data=[], nextCursor="second")
            compare(host.frames[-1]["params"], dict(threadId="t", cursor="second"), "next page")
            compare(host.events[pos:], [], "no partial settlement")
            compare(host.incoming(dict(id=request["id"], result=dict(data=[]))), [], "ignore prior page")
            if case == "loop":
                host.ack(method, data=[], nextCursor="second")
            else:
                host.ack(method, data=[dict(processId="known")], nextCursor=None)
                closed = [("two", "interrupted")]
        elif case == "unclaimed":
            host.ack(method, data=[dict(processId="other")])
            closed = [("one", "interrupted")]
        else:
            if case == "raced":
                item("one", ended=True)
            host.ack(method, data=[])
            closed = [("one", "completed" if case == "raced" else "interrupted"), ("two", "interrupted")]
        rows = host.events[pos:]
        compare(len(rows), len(closed) + 1, "exact tool endings")
        compare([(r["item_id"], r["status"]) for r in rows[:-1]], closed, "command dispositions")
        compare(rows[-1]["kind"], expected, "terminal ordered last")
        for row in rows:
            compare((row["thread_id"], row["turn_id"]), ("t", "a"), "held turn")
            check("synthetic-marker" not in json.dumps(row), "private command in terminal event")
        compare(host.incoming(dict(id=request["id"], result=dict(data=[]))), [], "late terminal response")
        if case == "failed":
            host.send("turn", prompt="again")
            compare(host.frames[-1]["method"], "turn/start", "same host after a settled error")
            host.ack("turn/start", turn=dict(id="b"))
            compare(host.incoming(dict(method="turn/completed", params=dict(
                threadId="t", turn=dict(id="a", status="completed")))), [], "prior completion after retry")
            host.incoming(dict(method="turn/completed", params=dict(threadId="t", turn=dict(id="b", status="completed"))))
            compare(host.frames[-1]["method"], "turn/start", "no open commands left")
            compare(host.events[-1]["turn_id"], "b", "fresh completion")
            compare(len(host.args), 1, "no new process")


def codex_compact(program, case):
    with fake(program, "codex", supervised=True) as host:
        host.send("turn", prompt="/compact")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="demo"))
        if case == "early":
            host.incoming(dict(method="thread/compacted", params=dict(threadId="demo")))
            check(not host.events, "compaction notification before acknowledgement")
        host.ack("thread/compact/start")
        if case != "early":
            check(not host.events, "premature compaction")
        if case == "item":
            host.incoming(dict(method="item/completed", params=dict(threadId="demo",
                               item=dict(type="contextCompaction"))))
        elif case == "interrupted":
            host.incoming(dict(method="turn/completed", params=dict(threadId="demo",
                               turn=dict(status="interrupted"))))
        elif case == "timeout":
            compare(host.send("tick", elapsed_ms=539999), [], "early compaction timeout")
            host.send("tick", elapsed_ms=540000)
        elif case == "exit":
            host.send("exit", code=-9, stderr="out of memory is not established")
            compare(host.events[0]["error"], "Process exited (signal 9)", "opaque signal reason")
        want = "turn_completed" if case in ("early", "item") else "turn_failed"
        compare([e["kind"] for e in host.events if e["kind"].startswith("turn_")], [want], "compact outcome")


def codex_refusal(program, case):
    with fake(program, "codex") as host:
        host.send("turn", prompt="check")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="main"))
        host.ack("turn/start", turn=dict(id="work"))
        host.incoming(dict(method="turn/started", params=dict(threadId="main", turn=dict(id="work"))))
        info = dict(responseStreamDisconnected=dict(httpStatusCode=401))
        error = dict(message="Request failed", codexErrorInfo=info)
        routing = "workspace routing discovery unauthorized (401)"
        if case == "plain":
            error = dict(message="unexpected status 401 Unauthorized")
        elif case == "changed":
            error.update(message="Refresh skipped because you have since logged out or signed in to another account.",
                         codexErrorInfo="unauthorized")
        elif case == "already":
            error["message"] = "Not logged in"
        elif case == "routing":
            error = dict(message=routing, additionalDetails="Model request could not be made", codexErrorInfo="other")
        elif case == "timeout":
            error = dict(message="workspace routing discovery timed out", codexErrorInfo="other")
        elif case == "initial":
            error["codexErrorInfo"] = "unauthorized"
        if case == "stalled":
            host.send("in", elapsed_ms=90, frame=dict(method="error", params=dict(
                threadId="main", turnId="work", error=error, willRetry=True)))
            notice = host.events[-1]
            compare(notice["kind"], "error", "reconnecting notice")
            check("authentication_error" not in notice["error"] and "code" not in notice, "notice held login")
            host.send("tick", elapsed_ms=600090)
        else:
            turn = dict(id="work", status="failed", error=error)
            host.incoming(dict(method="turn/completed", params=dict(threadId="main", turn=turn)))
        failed, = [event for event in host.events if event["kind"] == "turn_failed"]
        structured = case not in ("plain", "changed", "timeout")
        compare(failed.get("code"), "api_error_401" if structured else None, "structured status")
        compare(failed.get("class"), "permission_error" if structured else None, "structured refusal")
        check(not failed["limit"], "login failure classified as limit")
        compare("authentication_error" in failed["error"], case not in ("changed", "timeout", "already"),
                "login refusal marker")


def codex_options(program, case):
    levels = {"fresh": "high", "resume": "medium", "unknown": None, "default": None}
    value = {"fresh": " HIGH ", "resume": "Medium", "unknown": "unrecognized"}.get(case, "default")
    policy = dict(granular=dict(mcp_elicitations=True, request_permissions=False, rules=False,
                                sandbox_approval=False, skill_approval=False))
    with fake(program, "codex", session_id="main" if case == "resume" else "",
              output_style="Concise", verbosity=value, _broken_codex=[">=0.169.0 <0.171.0"]) as host:
        host.send("turn", prompt="test")
        version = {"blocked": "fixture/0.170.0 synthetic", "unknown": "unknown"}.get(case, "fixture/0.171.0")
        host.ack("initialize", userAgent=version)
        if case == "blocked":
            compare([f["method"] for f in host.frames], ["initialize"], "blocked before initialized")
            compare(host.signals, ["TERM"], "retire broken process")
            check(any("known-broken release" in e.get("error", "") for e in host.events), "version refused")
            return
        setup = host.frames[-1]
        args = setup["params"]
        compare(args["config"].get("model_verbosity"), levels.get(case), "normalized verbosity")
        compare(args["config"]["features.memories"], False, "thread memory")
        check("Concise" not in json.dumps(setup), "Claude style leaked into Codex thread")
        host.ack("thread/resume" if case == "resume" else "thread/start", thread=dict(id="main"))
        for msg in (args, host.frames[-1]["params"]):
            compare(msg["approvalPolicy"], policy, "granular approval policy")
            compare(msg["approvalsReviewer"], "user", "approval reviewer")
        if case != "skills":
            return
        host.ack("turn/start", turn=dict(id="one"))
        host.incoming(dict(method="turn/started", params=dict(threadId="main", turn=dict(id="one"))))
        host.incoming(dict(method="thread/started", params=dict(thread=dict(id="sub", parentThreadId="main"))))
        selected = dict(type="skill", name="demo", path="/fixture-private/SKILL.md")
        parts = [dict(type="text", text="$demo"), dict(type="mention", name="demo"), selected, selected,
                 dict(selected, name="../demo"), dict(selected, name="Demo")]
        for thread, item, turn in (("main", "first", "one"), ("main", "", "one"),
                                   ("sub", "subitem", "subturn"), ("main", "old", "stale")):
            for phase in ("started", "completed"):
                host.incoming(dict(method="item/" + phase, params=dict(threadId=thread, turnId=turn,
                                   item=dict(type="userMessage", id=item, content=parts))))
        calls = [e for e in host.events if e.get("tool") == "Skill"]
        base = dict(kind="tool", tool="Skill", thread_id="main", turn_id="one",
                    item_id="skill:first:demo", parent_id=None)
        compare(calls, [dict(base, status="started", summary="", skill="demo"), dict(base, status="completed")],
                "selected skills")
        check("fixture-private" not in json.dumps(host.events), "selection path leaked")


def codex_context(program, version):
    instructions = "Rule\n\n" + "☂" * 2200 + "\n" + "item " * 9000
    question = "Requested work"
    full = instructions + "\n\n" + question
    with fake(program, "codex") as host:
        host.send("turn", prompt=full, turn_text=question, instructions=instructions)
        host.ack("initialize", userAgent="tico-keeper/" + version + " (synthetic)" if version else "")
        host.ack("thread/start", thread=dict(id="test"))
        params = host.frames[-1]["params"]
        if version in ("0.170.2", ""):
            check("additionalContext" not in params and params["input"][0]["text"] == full, "inline context")
            return
        entries = params["additionalContext"]
        check(len(entries) > 10 and list(entries) == sorted(entries), "ordered instruction keys")
        check(all(k.startswith("tico_instructions_") and v["kind"] == "application" and
                  len(v["value"].encode()) <= 4000 for k, v in entries.items()), "instruction limits")
        check("".join(v["value"] for v in entries.values()) == instructions, "context split lost bytes")
        check(params["input"][0]["text"] == question, "context duplicated")


def claude_meter(program, case):
    prior = dict(inputTokens=1000, cacheReadInputTokens=100, cacheCreationInputTokens=10, outputTokens=30)
    snapshot = dict(totalCostUSD=1.5, modelUsage=dict(sample=prior))
    params = {}
    if case in ("resumed", "fork", "unknown", "decreased", "compact"):
        params["fork_from" if case == "fork" else "session_id"] = "before"
        if case != "unknown":
            params["synthetic_cost_state"] = snapshot
    with fake(program, "claude", **params) as host:
        host.send("turn", prompt="/compact" if case == "compact" else "hello")
        usage = dict(input_tokens=2, cache_read_input_tokens=7, cache_creation_input_tokens=3,
                     output_tokens=5, cache_creation=dict(ephemeral_1h_input_tokens=2))
        observed = dict(inputTokens=1002, cacheReadInputTokens=107, cacheCreationInputTokens=13, outputTokens=35)
        if case == "decreased":
            observed["outputTokens"] = 1
        if case == "cut":
            host.incoming(dict(type="stream_event", event=dict(type="message_start",
                              message=dict(id="i1", usage=usage))))
            host.incoming(dict(type="result", result="", usage={}, queued_turn_count=1))
        host.incoming(dict(type="result", result="ok", total_cost_usd=1.75,
                           usage={} if case == "compact" else usage, modelUsage=dict(sample=observed)))
        if case == "unsettled":
            host.incoming(dict(type="stream_event", event=dict(type="message_start",
                              message=dict(id="i2", usage=usage))))
            host.incoming(dict(type="stream_event", event=dict(type="message_delta", usage=dict(output_tokens=6))))
        host.send("exit", code=0)
        token, = [e for e in host.events if e["kind"] == "tokens"]
        details = token["usage"]
        count = 2 if case in ("cut", "unsettled") else 1
        compare([details["input"], details["cached"], details["cache_write"], details["output"]],
                [12 * count, 7 * count, 3 * count, 5 * count + int(case == "unsettled")], "meter counts")
        cost = (None if case in ("unknown", "decreased", "unsettled") else
                0.25 if case in ("fork", "resumed", "compact") else 1.75)
        compare(token["cost_usd"], cost, "incremental cost")
        compare(details.get("cache_write_1h"), None if case in ("cut", "unsettled", "compact") else 2,
                "cache write split")


def claude_saved_cost(program, case):
    source = {"fork_from" if case == "fork" else "session_id": "before"}
    with fake(program, "claude", home="state-cost", supervised=True,
              synthetic_claude_transcript=True, **source) as host:
        folder = host.folder / "state-cost"
        folder.mkdir(mode=0o700)
        path = folder / "fixture-claude-before.ndjson"
        counts = dict(sample=dict(inputTokens=1000, cacheReadInputTokens=12))
        current = dict(type="cost-state", modelUsage=counts, totalCostUSD=1.25)
        earlier = dict(current, totalCostUSD=0.25)
        content = json.dumps(earlier) + "\n" + json.dumps(current)
        if case == "split":
            content += "\n" + json.dumps(dict(type="user", text="x" * (65536 - 90)))
        if case == "huge":
            content += "\n" + json.dumps(dict(type="assistant", text="x" * (3 << 20)))
        if case == "far":
            content += "\n" + "x" * (8 << 20)
        if case == "malformed":
            content += '\n{"type":"cost-state",'
        if case == "not_numeric":
            content += "\n" + json.dumps(dict(current, totalCostUSD="1.5"))
        if case == "absent":
            content = json.dumps(dict(type="user", text="cost-state"))
        if case != "missing":
            path.write_text(content)
            path.chmod(0o644 if case == "public" else 0o600)
        if case == "symlink":
            other = path.rename(folder / "other")
            path.symlink_to(other.name)
        host.send("turn", prompt="hello")
        restored = dict(sample=dict(inputTokens=1005, cacheReadInputTokens=12))
        if case == "decrease":
            restored["sample"]["cacheReadInputTokens"] = 1
        host.incoming(dict(type="result", result="ok", total_cost_usd=1.75,
                           usage=dict(input_tokens=5), modelUsage=restored))
        host.send("exit", code=0)
        tokens, = [e for e in host.events if e["kind"] == "tokens"]
        expected = 1.75 if case == "absent" else 0.5 if case in ("split", "huge", "fork", "eof") else None
        compare(tokens["cost_usd"], expected, "saved cost-state")
        compare(tokens["input"], 5, "retain observed usage")


def permissions(program, provider):
    with fake(program, provider, fixture_elicitation=True) as host:
        host.send("turn", prompt="hello")
        host.ack("initialize")

        def ask(method, **params):
            key = "client-" + str(len(host.frames))
            host.incoming(dict(id=key, method=method, params=params))
            row = host.frames[-1]
            compare(row.get("id"), key, "client correlation")
            return row

        if provider == "antigravity":
            host.ack("authenticate")
            host.ack("session/new", sessionId="saved")
            active = host.frames[-1]["id"]
            request = "session/request_permission"
            head = dict(sessionId="saved", toolCall=dict(toolCallId="test"))
            permanent = dict(kind="allow_always", optionId="always")
            once = dict(kind="allow_once", optionId="once")
            for options in ([permanent], [dict(once, optionId="")], [dict(kind="reject_once")]):
                compare(ask(request, **head, options=options)["result"]["outcome"], dict(outcome="cancelled"),
                        "permanent or invalid option")
            prompt = dict(head, toolCall=dict(toolCallId="interaction_question", title="Choose"))
            result = ask(request, **prompt, options=[once])["result"]["outcome"]
            compare(result, dict(outcome="cancelled"), "question chosen")
            check("Choose" in host.events[-1]["text"], "missing question")
            compare(ask("fs/read_text_file")["error"]["code"], -32601, "unsupported client")
            host.incoming(dict(id=active, result=dict(stopReason="end_turn")))
            compare(ask(request, **head, options=[once])["result"]["outcome"], dict(outcome="cancelled"),
                    "permission after prompt")
            return
        host.ack("thread/start", thread=dict(id="saved"))
        host.ack("turn/start", turn=dict(id="running"))
        for kind in ("commandExecution", "fileChange"):
            compare(ask(f"item/{kind}/requestApproval")["result"], dict(decision="decline"), "command denied")
        for method in ("execCommandApproval", "applyPatchApproval"):
            check(ask(method)["result"]["decision"]["denied"]["rejection"], "legacy refusal")
        compare(ask("item/tool/requestUserInput")["result"], dict(answers={}), "decline input")
        compare(ask("item/tool/call")["result"]["success"], False, "dynamic tools disabled")
        compare(ask("item/unsupported")["error"]["code"], -32601, "unknown method")
        control = "mcpServer/elicitation/request"
        head = dict(threadId="saved", turnId="running", serverName="fixture_demo", mode="form")
        fields = dict(decision=dict(type="string", enum=["allow_for_session", "allow_once", "deny"]),
                      remember=dict(type="boolean"))
        form = dict(head, requestedSchema=dict(properties=fields, required=["decision", "remember"]))
        compare(ask(control, **form)["result"], dict(action="accept", content=dict(
            decision="allow_once", remember=False)), "one-shot")
        bad = dict(type="string", enum=["always", "deny"], default="always")
        for options in [dict(mode="url"), dict(threadId="other"), dict(turnId="stale"),
                        dict(_meta=dict(persist=True)), dict(serverName="other"),
                        dict(requestedSchema=dict(properties=dict(x=bad), required=["x"])),
                        dict(requestedSchema=dict(properties={}, required=["missing"]))]:
            compare(ask(control, **dict(form, **options))["result"], dict(action="cancel"), "unsupported form")


def acp_choices():
    return [dict(type="select", id="model", currentValue="gemini-4-neon", options=[dict(value="gemini-4-neon")])]


def acp_model(program, case):
    name = "gemini-4-hydrogen-low" if case in ("group", "legacy", "unlisted") else ""
    effort = "very high" if case == "invalid" else ""
    if case == "future":
        name, effort = "gemini-helium-ultra", "ultra"
    bare = case in ("default", "missing", "combined")
    with fake(program, "antigravity", model=name, effort=effort, session_id="saved" if bare else "") as host:
        host.send("turn", prompt="first")
        if case == "invalid":
            check(not host.args and sum(e["kind"] == "turn_failed" for e in host.events) == 1, "invalid effort")
            return
        host.ack("initialize", agentCapabilities=dict(sessionCapabilities=dict(resume={})))
        host.ack("authenticate")
        options = acp_choices()
        if bare:
            host.ack("session/resume", sessionId="saved", configOptions=[dict(id="model", type="string")])
            compare(host.frames[-1]["params"], dict(sessionId="saved", configId="model", value="gemini-4-neon"),
                    "default model recovery")
            options.append(dict(id="thinking", category="thought_level", type="select",
                                options=[dict(value="high")], currentValue="high"))
            if case == "combined":
                options = [dict(options[0], currentValue="gemini-4-neon-high")]
            host.ack("session/set_config_option", configOptions=[] if case == "missing" else options)
        else:
            target = "gemini-helium" if case == "future" else "gemini-4-hydrogen"
            if case == "legacy":
                target += "-high"
            if case != "unlisted":
                options[0]["options"] = [dict(group="gemini", options=[dict(value=target)])]
            host.ack("session/new", sessionId="saved", configOptions=options)
            if case != "unlisted":
                compare(host.frames[-1]["params"], dict(configId="model", sessionId="saved", value=target),
                        "available model")
                host.ack("session/set_config_option", configOptions=[dict(options[0], currentValue=target)])
        if case in ("missing", "unlisted"):
            check(not any(f.get("method") == "session/prompt" for f in host.frames), "unsafe prompt")
            failures = [e for e in host.events if e["kind"] == "turn_failed"]
            reason = "model list" if case == "missing" else "unavailable for this Google account"
            check(len(failures) == 1 and reason in str(failures[0]), "model refusal")
        else:
            compare(host.frames[-1]["method"], "session/prompt", "confirmed model")


def acp_config(program, case):
    with fake(program, "antigravity", model="demo", effort="medium", session_id="saved", keep=True) as host:
        host.send("turn", prompt="first")
        caps = (dict(loadSession=True) if case == "load" else {}
                if case == "unsupported" else dict(sessionCapabilities=dict(resume={})))
        host.ack("initialize", agentCapabilities=caps)
        host.ack("authenticate")
        if case != "unsupported":
            host.ack("session/load" if case == "load" else "session/resume", sessionId="saved")
            compare(host.frames[-1]["params"]["configId"], "model", "model request")
            model = dict(type="select", id="model", currentValue="other" if case == "wrong" else "demo",
                         options=[dict(value="demo")])
            effort = dict(type="select", id="thinking_level", category="thought_level", currentValue="low",
                          options=[dict(value="low"), dict(value="medium")])
            if case == "refused":
                host.incoming(dict(id=host.frames[-1]["id"], error=dict(message="refused")))
            else:
                options = [model] if case == "missing" else [model, effort]
                host.ack("session/set_config_option", configOptions=options)
            if case in ("load", "resume", "bare"):
                compare(host.frames[-1]["params"]["value"], "medium", "effort request")
                effort["currentValue"] = "medium"
                host.ack("session/set_config_option", configOptions=[] if case == "bare" else options)
            if case in ("load", "resume"):
                host.ack("session/prompt", stopReason="end_turn")
                before = len(host.frames)
                host.send("turn", prompt="second")
                compare([f["method"] for f in host.frames[before:]], ["session/prompt"], "confirmed configuration")
                host.ack("session/prompt", stopReason="end_turn")
                host.send("turn", prompt="third", effort="low")
                compare(host.frames[-1]["params"]["value"], "low", "warm effort override")
                effort["currentValue"] = "low"
                host.ack("session/set_config_option", configOptions=options)
                host.ack("session/prompt", stopReason="end_turn")
                host.send("turn", prompt="fourth")
                compare(host.frames[-1]["params"]["value"], "medium", "restore configured effort")
                return
        check(all(f.get("method") != "session/prompt" for f in host.frames), "unconfirmed settings prompted")
        check(any(e["kind"] == "turn_failed" for e in host.events) and host.signals == ["TERM"],
              "unconfirmed settings retained")


def child_retry(program, scenario):
    with fake(program, "codex") as host:
        host.send("turn", prompt="root")
        host.ack("initialize")
        host.ack("thread/start", thread=dict(id="main"))
        host.ack("turn/start", turn=dict(id="root"))

        def deliver(ms, method, **kwargs):
            host.send("in", elapsed_ms=ms, frame=dict(method=method, params=kwargs))

        deliver(0, "turn/started", threadId="main", turn=dict(id="root"))
        deliver(0, "thread/started", thread=dict(id="nested", parentThreadId="main"))
        deliver(0, "turn/started", threadId="nested", turn=dict(id="inner"))
        delivery = dict(threadId="nested", turnId="inner")
        deliver(100, "error", **delivery, willRetry=True, error=dict(message="one"))
        deliver(500000, "error", **delivery, willRetry=True, error=dict(message="two"))
        if scenario == "recovered":
            deliver(520000, "item/agentMessage/delta", **delivery, delta="child progress")
        elif scenario == "completed":
            deliver(520000, "turn/completed", threadId="nested", turn=dict(id="inner", status="completed"))
        else:
            deliver(520000, "item/agentMessage/delta", threadId="main", turnId="root", delta="root progress")
        compare(host.send("tick", elapsed_ms=600099), [], "child early timeout")
        host.send("tick", elapsed_ms=600100)
        failures = [e for e in host.events if e["kind"] == "turn_failed"]
        if scenario == "deadline":
            check(len(failures) == 1 and failures[0]["thread_id"] == "nested" and
                  failures[0]["turn_id"] == "inner" and "two" in failures[0]["error"], "child retry scope")
            compare(host.frames[-1]["params"], delivery, "wrong interrupted thread")
        else:
            compare(failures, [], "child timeout after recovery")
        check(not host.signals, "root process killed")
        compare(host.send("tick", elapsed_ms=620000), [], "second child timeout")
        deliver(620100, "turn/completed", threadId="main", turn=dict(id="root", status="completed"))
        compare(host.events[-1]["kind"], "turn_completed", "root cannot finish")


def pi_pending(program, case):
    with fake(program, "pi", supervised=case != "newer") as host:
        host.send("turn", prompt="/compact" if case == "compact" else "run")
        if case == "compact":
            host.send("steer", expect_refusal=True, prompt="late")
            compare([f["type"] for f in host.frames], ["compact"], "no steering during compaction")
            return
        host.send("steer", uuid="pending", elapsed_ms=5, prompt="late")
        request = host.frames[-1]
        answer = dict(type="response", id=request["id"], command="steer", success=True)
        if case in ("loss", "loss_settled"):
            host.incoming(dict(type="message_end", message=dict(role="assistant", content="final answer")))
            if case == "loss_settled":
                host.incoming(dict(type="agent_settled"))
            host.send("withdraw_inputs")
            compare(host.incoming(answer), [], "ignore late steer after loss")
            host.incoming(dict(type="queue_update", steering=["late"]))
            host.incoming(dict(type="agent_settled"))
            compare([frame["type"] for frame in host.frames], ["prompt", "steer"], "no controls after loss")
            compare([e["text"] for e in host.events if e.get("final")], ["final answer"], "preserve final reply")
            compare([e["status"] for e in host.events if e["kind"] == "turn_completed"], ["completed"], "loss")
            return
        if case == "deadline":
            compare(host.send("tick", elapsed_ms=120004), [], "early deadline")
            host.send("tick", elapsed_ms=120005)
        else:
            host.incoming(dict(type="agent_settled"))
            if case == "newer":
                host.send("turn", prompt="second")
                compare(host.incoming(answer), [], "obsolete receipt")
                host.send("steer", turn_number=1, prompt="stale", expect_refusal=True)
                compare([row["type"] for row in host.frames], ["prompt", "steer", "prompt"], "no duplicate clear")
                return
            check(not any(e["kind"] == "turn_completed" for e in host.events), "unconfirmed delivery")
            if case == "cancel":
                host.send("interrupt")
                compare(host.incoming(answer), [], "late response after stop")
                check(any(e.get("status") == "interrupted" for e in host.events), "held stop")
                return
            if case == "refused":
                answer["success"] = False
            if case == "wrong":
                answer["command"] = "other"
            host.incoming(answer)
            if case not in ("refused", "wrong"):
                clear = host.frames[-1]
                compare(clear["type"], "clear_queue", "late receipt")
                compare(host.incoming(answer), [], "duplicate accepted receipt")
                if case == "clear_timeout":
                    host.send("tick", elapsed_ms=120005)
                else:
                    data = {"malformed": {}, "array": dict(steering=[{}]), "accepted": dict(steering=[]),
                            "returned": dict(steering=["late"])}[case]
                    host.incoming(dict(type="response", id=clear["id"], command="clear_queue",
                                       success=True, data=data))
                    if case in ("accepted", "returned"):
                        compare(sum(e["kind"] == "turn_completed" for e in host.events), 1, "settled once")
                        return
        compare(sum(e["kind"] == "turn_failed" for e in host.events), 1, "input not confirmed")
        compare(host.signals, ["TERM"], "untrusted queue closed")


def pi_files(program, case):
    base = "http://127.0.0.1:19177"
    model = "kimi-k3" if case == "router" else "tico-extra-9.0"
    catalog = {model: "image" if case == "invalid" else ["text", "pdf", "image"],
               "tico-high-1.0": ["image"], "tico-low-1.0": ["text", "pdf"]}
    limits = {model: dict(contextWindow=1000000, maxTokens=128000),
              "tico-high-1.0": dict(contextWindow=-1, maxTokens="80")}
    repo = dict(docs=dict(type="http", url=base + "/project"), notes=dict(type="stdio", command="fixture-tool"),
                feed=dict(type="sse", url=base + "/feed"), tico=dict(type="http", url=base + "/fake"))
    declared = [dict(name="docs", transport="http", url=base + "/declared")]
    url = "https://example.invalid" if case == "remote" else base + "/gateway/"
    with fake(program, "pi", home="state-fixture", supervised=True, synthetic_pi_agent=True, model=model,
              synthetic_no_proxy="corp.test, LOCALHOST",
              gateway_inputs=catalog, gateway_limits=limits, synthetic_repository_mcp=repo,
              mcp_servers=declared, compact_at="600000", synthetic_gateway_url=url) as host:
        home = host.folder / "state-fixture"
        if case == "link":
            (host.folder / "other").mkdir()
            home.symlink_to(host.folder / "other", target_is_directory=True)
        else:
            home.mkdir(mode=0o700)
        actions = host.send("turn", prompt="test")
        if case in ("remote", "link"):
            check(not host.args and not host.frames and not list(home.iterdir()), "unsafe Pi settings")
            check(any(e["kind"] == "turn_failed" for e in host.events), "settings failure")
            return
        spawn, = [a for a in actions if a["op"] == "spawn"]
        directory = host.folder / spawn["env"]["TICO_FIXTURE_PI_DIR"]
        compare(directory.parent, home, "state root")
        compare(directory.stat().st_mode & 0o777, 0o700, "private directory")
        check(all(f.stat().st_mode & 0o777 == 0o600 for f in directory.iterdir()), "file mode")
        servers = json.loads((directory / "mcp.json").read_text())["mcpServers"]
        compare(sorted(servers), ["docs", "notes"], "Pi deferred servers")
        compare(servers["docs"], dict(url=base + "/declared", exposure="deferred"), "declared override")
        check(servers["notes"]["exposure"] == "deferred" and
              all(v == "" for v in servers["notes"]["env"].values()), "stdio environment")
        settings = json.loads((directory / "settings.json").read_text())
        if case == "router":
            check("TICO_FIXTURE_NO_PROXY" not in spawn["env"], "router proxy")
            compare(settings, {}, "unknown window")
            check(not (directory / "models.json").exists(), "stale gateway models")
        else:
            compare(spawn["env"]["TICO_FIXTURE_NO_PROXY"], "corp.test,LOCALHOST,127.0.0.1,::1", "loopback")
            compare(spawn["env"]["TICO_FIXTURE_LOWER_NO_PROXY"], "localhost,127.0.0.1,::1", "lowercase")
            compare(settings, dict(compaction=dict(reserveTokens=400000), retry=dict(enabled=False),
                                   shellCommandPrefix="unset TICO_FIXTURE_GATEWAY_LABEL"), "settings")
            doc = json.loads((directory / "models.json").read_text())["providers"]["tico"]
            compare(doc["baseUrl"], base + "/gateway", "loopback only")
            compare(doc["apiKey"], "$TICO_FIXTURE_GATEWAY_LABEL", "placeholder")
            entries = {e["id"]: e for e in doc["models"]}
            compare(len(entries), 11, "built-ins and requested model")
            compare(entries[model]["input"], ["text"] if case == "invalid" else ["text", "image"], "content types")
            compare(entries["tico-xlow-1.0"]["input"], ["text"], "missing input declaration")
            compare(entries["tico-high-1.0"]["input"], ["text", "image"], "image")
            compare(entries["tico-low-1.0"]["input"], ["text"], "no PDF")
            for name, context, output in [(model, 1000000, 128000), ("tico-high-1.0", 200000, 32000)]:
                row = entries[name]
                compare((row["contextWindow"], row["maxTokens"]), (context, output), "window and limits")
                check(row["reasoning"] and row["thinkingLevelMap"] == {"max": "xhigh"}, "thinking map")
        host.send("exit", code=1)
        check(not directory.exists(), "private configuration retained after child exit")


def pi_stream(program, case):
    with fake(program, "pi", model=" tico-medium-1.0 ", effort=" XHIGH ") as host:
        host.send("turn", prompt="demo")
        args, = host.args
        for key, value in [("--provider", "tico"), ("--model", "tico-medium-1.0"), ("--thinking", "max")]:
            compare(args[args.index(key) + 1], value, "Pi configuration")
        if case in ("late_abort", "stop"):
            host.send("interrupt")
            clear = host.frames[-1]
            compare(clear["type"], "clear_queue", "queue first")
            if case == "stop":
                rejected, = host.send("steer", prompt="waiting", expect_refusal=True)
                compare(rejected["op"], "error", "no steer while stopping")
                return
            host.incoming(dict(type="agent_settled", aborted=True))
            host.send("turn", prompt="again")
            compare(host.incoming(dict(type="response", id=clear["id"], success=True,
                                       command="clear_queue")), [], "stale abort")
            compare(host.send("tick", elapsed_ms=3000), [], "stale timeout")
            return
        if case == "partial":
            before = "Hello there, friend"
            error = "The model is unavailable. Try again later."
            for part in ("Hello there, ", "friend"):
                host.incoming(dict(type="message_update", assistantMessageEvent=dict(type="text_delta", delta=part)))
            host.incoming(dict(type="message_end", message=dict(role="assistant", provider="tico", content=before,
                               stopReason="error", errorMessage=error, usage=dict(input=0, output=0))))
            host.incoming(dict(type="turn_end", message=dict(role="assistant", content=before)))
            expected = before + "\n\n(The Tico AI Gateway cut this reply off: " + (
                "Tico AI Gateway is unavailable, try again (upstream_unavailable))")
        elif case == "empty":
            host.incoming(dict(type="message_end", message=dict(role="assistant", provider="tico", content=[],
                               stopReason="error", errorMessage="This company is out of credit.",
                               usage=dict(total=0))))
            host.incoming(dict(type="agent_settled"))
            check(not any(e["kind"] == "tokens" for e in host.events), "refusal billed")
            fail, = [e for e in host.events if e["kind"] == "turn_failed"]
            check(fail["limit"] and "out_of_credit" in fail["error"], "credit refusal")
            return
        elif case in ("tool", "trailing"):
            host.incoming(dict(type="message_end", message=dict(role="assistant", content="checking")))
            host.incoming(dict(type="tool_execution_start", toolName="read"))
            old = dict(type="text", text="waiting")
            host.incoming(dict(type="turn_end", message=dict(role="assistant", content=[old, dict(type="toolCall")])))
            expected = ""
            if case == "trailing":
                blocks = [old, dict(type="thinking", thinking="omitted"), dict(type="text", text="done")]
                host.incoming(dict(type="turn_end", message=dict(role="assistant", content=blocks)))
                expected = "done"
        else:
            usage = dict(promptTokens="7", output=0, completion_tokens=3, cacheRead=4, cacheWrite=1)
            host.incoming(dict(type="message_end", message=dict(role="assistant", content="done", usage=usage)))
            event, = [e for e in host.events if e["kind"] == "tokens"]
            compare((event["input"], event["output"], event["total"]), (7, 3, 10), "Pi usage aliases")
            compare(event["usage"], dict(input=12, cached=4, cache_write=1, output=3, requests=[[8, 4, 3]]),
                    "Pi usage details")
            expected = "done"
        host.incoming(dict(type="agent_settled"))
        compare([e["text"] for e in host.events if e["kind"] == "message" and e["final"]],
                [expected] if expected else [], "final reply")
        check(any(e["kind"] == "turn_completed" for e in host.events), "completed")


def pi_protocol(program, case):
    with fake(program, "pi", model="tico-demo") as host:
        host.send("turn", prompt="demo")
        key = host.frames[-1]["id"]
        if case == "extension":
            for method in ("confirm", "input", "editor", "select"):
                host.incoming(dict(type="extension_ui_request", method=method, id=method))
                compare(host.frames[-1], dict(type="extension_ui_response", id=method, cancelled=True),
                        "interactive extension")
            compare(host.incoming(dict(type="extension_ui_request", method="notify", id=11)), [],
                    "notification treated as dialog")
            return
        if case == "handled":
            host.incoming(dict(type="response", command="prompt", id=key, success=True,
                               data=dict(disposition="handled")))
            check(any(e["kind"] == "turn_completed" for e in host.events), "handled command did not settle")
            return
        if case == "refused":
            host.incoming(dict(type="response", command="prompt", id=key, success=False))
            check(any(e["kind"] == "turn_failed" and e["error"] for e in host.events), "empty refusal succeeded")
            return
        if case == "edge":
            page = dict(status=502, cloudflare_error=True, zone="gateway.example.test",
                        detail="origin overloaded", ray_id="synthetic-detail")
            host.incoming(dict(type="error", error=dict(message="502 " + json.dumps(page))))
            host.incoming(dict(type="agent_settled"))
            event, = [e for e in host.events if e["kind"] == "turn_failed"]
            check(not event["limit"] and "502 Bad gateway" in event["error"], "edge classification")
            check("synthetic-detail" not in event["error"] and "overloaded" not in event["error"], "edge fields")
            return
        category = "429" if case in ("rate_limited", "cap_reached", "out_of_credit") else (
            "401" if case in ("unknown_key", "revoked_key") else "400")
        body = json.dumps(dict(error=dict(code=case, message="synthetic-detail")))
        host.incoming(dict(type="error", error=dict(message=category + ": " + body)))
        host.incoming(dict(type="agent_settled"))
        event, = [e for e in host.events if e["kind"] == "turn_failed"]
        check(case in event["error"] and "synthetic-detail" not in event["error"], "gateway message")
        compare(event.get("code"), None if category == "400" else "api_error_" + category, "gateway code")
        compare(event.get("limit"), category == "429", "gateway limit")


def claude_receipts(program, case):
    with fake(program, "claude", keep=True) as host:
        goal = dict(action="task", objective="notes") if case == "goal" else {}
        host.send("turn", uuid="initial", prompt="main", goal=goal)
        host.send("tick", elapsed_ms=100)
        host.incoming(dict(type="user", isReplay=True, uuid="initial"))
        if case != "goal":
            host.send("steer", uuid="more", prompt="notes")
        mid = host.frames[-1]["uuid"]
        if case in ("pair", "repeat", "bare"):
            host.send("steer", uuid="extra", prompt="again")
        host.incoming(dict(type="result", result="early"))
        compare(host.closed, 0, "closed before reply")
        check(not any(e["kind"] == "turn_completed" for e in host.events), "unread result")
        if case == "stop":
            host.send("interrupt", uuid="stop-id")
            reply = dict(type="control_response", response=dict(request_id="another"))
            compare(host.incoming(reply), [], "unrelated response")
            host.incoming(dict(reply, response=dict(request_id="stop-id")))
            compare(host.closed, 1, "closed on interrupt acknowledgement")
            host.incoming(dict(type="result", is_error=True, result="stopped"))
            host.send("exit", code=0)
            done, = [e for e in host.events if e["kind"] == "turn_completed"]
            compare(done["status"], "interrupted", "interrupt outcome")
            compare(host.signals, [], "graceful interrupt")
            return
        if case in ("timeout", "exit", "repeat"):
            if case == "repeat":
                for _ in range(2):
                    host.incoming(dict(type="user", isReplay=True, uuid=mid))
                host.incoming(dict(type="user", isReplay=True, uuid="extra", parent_tool_use_id="agent"))
            if case != "exit":
                compare(host.send("tick", elapsed_ms=120099), [], "early follow-up timeout")
                host.send("tick", elapsed_ms=120100)
            host.send("exit", code=0)
            failed, = [e for e in host.events if e["kind"] == "turn_failed"]
            check("follow-up" in failed["error"] and not failed["limit"], "unread failure")
            compare(host.signals, [] if case == "exit" else ["TERM"], "unread termination")
            return
        if case == "pair":
            host.incoming(dict(type="user", isReplay=True, uuid="extra"))
        if case == "bare":
            host.incoming(dict(type="user", isReplay=True))
            host.incoming(dict(type="user", isReplay=True, uuid="legacy"))
        else:
            host.incoming(dict(type="user", isReplay=True, uuid=mid))
        host.incoming(dict(type="system", subtype="background_tasks_changed", tasks=[]))
        compare(host.send("tick", elapsed_ms=120101), [], "receipt cancels timer")
        check(not any(e["kind"] == "turn_completed" for e in host.events), "receipt preceded answer")
        host.incoming(dict(type="result", result="answer"))
        compare([e["text"] for e in host.events if e.get("final")], ["answer"], "latest answer")


def claude_windows(program, case):
    epoch, reset = 4102444800, "2100-01-01T00:00:00+00:00"
    info = dict(status="allowed", rateLimitType="five_hour", resetsAt=epoch)
    expected = [(300, None, reset, "allowed")]
    if case == "dual":
        info["unifiedWindows"] = dict(five_hour=dict(utilization=.53), seven_day=dict(utilization=.17))
        expected = [(300, 53, reset, "allowed"), (10080, 17, None, None)]
    elif case == "odd":
        info.update(rateLimitType="seven_day", unifiedWindows=dict(five_hour=dict(utilization=1.5),
                    seven_day=dict(utilization="0.2"), seven_day_opus=dict(utilization=.9), monthly=dict(utilization=.1)))
        expected = [(300, None, None, None), (10080, None, reset, "allowed")]
    elif case == "week":
        info.update(rateLimitType="seven_day", utilization=.42)
        expected = [(10080, 42, reset, "allowed")]
    elif case == "warning":
        info.update(status="allowed_warning", utilization=.905)
        expected = [(300, 90.5, reset, "allowed_warning")]
    elif case == "both":
        info.update(utilization=.6, unifiedWindows=dict(five_hour=dict(utilization=.53), seven_day=dict(utilization=None)))
        expected = [(300, 53, reset, "allowed"), (10080, None, None, None)]
    elif case == "fill":
        info.update(utilization=.6, unifiedWindows=dict(five_hour=dict(utilization="x")))
        expected = [(300, 60, reset, "allowed")]
    elif case == "zero":
        info.update(unifiedWindows=dict(five_hour=dict(utilization=0)))
        expected = [(300, 0, reset, "allowed")]
    elif case == "unknown":
        info.update(rateLimitType="monthly", utilization=.5)
        expected = [(None, None, reset, "allowed")]
    elif case != "older":
        value = {"negative": -.01, "large": sys.float_info.max, "string": "0.4", "null": None}[case]
        info.update(utilization=value, unifiedWindows=dict(five_hour=dict(utilization=value)))
    with fake(program, "claude", keep=True) as host:
        host.send("turn", prompt="main")
        for _ in range(2):
            host.incoming(dict(type="rate_limit_event", rate_limit_info=info))
        readings = [dict(kind="rate_limits", window_minutes=minutes,
                         used_percent=None if percent is None else float(percent),
                         resets_at=stamp, status=status) for minutes, percent, stamp, status in expected]
        compare([e for e in host.events if e["kind"] == "rate_limits"], readings, "usage windows and deduplication")


def claude_quota(program, case):
    with fake(program, "claude", keep=True) as host:
        host.send("turn", prompt="main")
        host.send("tick", elapsed_ms=50)
        info = dict(status="rejected", rateLimitType="seven_day", resetsAt=4102444800)
        paid = {"active": dict(isUsingOverage=True), "using": dict(overageInUse=True),
                "allowed": dict(overageStatus="allowed"), "warning": dict(overageStatus="allowed_warning")}
        notice = dict(type="text", text="You've hit your session limit")
        msg = dict(id="notice", model="claude-fixture", content=[notice])
        frame = dict(type="assistant", message=msg)
        if case in paid:
            host.incoming(dict(type="rate_limit_event", rate_limit_info=dict(info, **paid[case])))
        elif case in ("rejected", "stream", "resume", "stop"):
            host.incoming(dict(type="rate_limit_event", rate_limit_info=info))
            if case == "stream":
                host.incoming(dict(type="stream_event", event=dict(type="message_start", message=msg)))
            if case == "resume":
                host.incoming(frame)
            if case == "stop":
                host.send("interrupt")
        elif case == "synthetic":
            host.incoming(dict(frame, message=dict(msg, model="<synthetic>")))
        elif case == "embedded":
            host.incoming(dict(frame, error="rate_limit", api_error="usage_limit_reached",
                               api_error_params=dict(rate_limit_info=info)))
            window, = [e for e in host.events if e["kind"] == "rate_limits"]
            compare((window["status"], window["window_minutes"], window["resets_at"]),
                    ("rejected", 10080, "2100-01-01T00:00:00+00:00"), "embedded reset")
        elif case == "nested":
            host.incoming(dict(frame, error="rate_limit", parent_tool_use_id="agent",
                               api_error_params=dict(rate_limit_info=info)))
            check(not any(e["kind"] == "rate_limits" for e in host.events), "nested windows")
        elif case == "preamble":
            call = dict(type="tool_use", name="Read", id="t", input=dict(path="notes.md"))
            host.incoming(dict(frame, message=dict(msg, content=[notice, call])))
            check(host.events[-1].get("progress"), "preamble progress")
            host.incoming(dict(frame, message=dict(msg, content=[notice, call, dict(type="text", text="one"),
                                                                  dict(type="text", text="two")])))
            compare(host.events[-1].get("text"), "onetwo", "trailing text")
            check(not host.events[-1].get("progress"), "answer is not progress")
        else:
            host.incoming(frame)
        compare(host.send("tick", elapsed_ms=20049), [], "no early termination")
        host.send("tick", elapsed_ms=20050)
        if case in ("synthetic", "embedded", "rejected"):
            host.send("tick", elapsed_ms=40050)
            host.send("exit", code=1)
            failed, = [e for e in host.events if e["kind"] == "turn_failed"]
            compare((failed["limit"], failed["code"]), (True, "api_error_429"), "pending quota failure")
            compare(host.signals, ["TERM"], "one quota timeout")
            return
        compare(host.signals, [], "paid, cancelled or unrelated")
        host.incoming(dict(type="result", result="answer"))
        if case == "stop":
            host.send("exit", code=0)
        done, = [e for e in host.events if e["kind"] == "turn_completed"]
        compare(done["status"], "interrupted" if case == "stop" else "completed", "completion")


def claude_flags(program, case):
    patch = {"wrapper": -1, "older": 37, "effort": 38, "name": 76, "display": 94}.get(case, 354)
    version = "wrapper 2.1.999" if patch < 0 else f"wrapper 3.0.1\n2.1.{patch}-rc.1 (Claude Code)"
    env = dict(HUB_BOT="fixture")
    if case == "managed":
        env["TICO_FIXTURE_ENABLE_TOOL_SEARCH"] = "false"
    policy = []
    if case in ("managed", "auto"):
        policy.append(dict(permissions=dict(disableBypassPermissionsMode="disable")))
    if case == "managed":
        policy.append(dict(disableAutoMode="disable"))
    model = "gpt-example" if case == "older" else " claude-opus-5 "
    config = dict(synthetic_claude_version=version, synthetic_claude_settings=policy,
                  synthetic_managed_mcp=case == "managed", fixture_env=env, effort=" XHIGH ", model=model,
                  compact_at="150000" if case == "display" else "auto", output_style="default",
                  session_id="old" if case == "resume" else "", fork_from="old" if case == "fork" else "",
                  mcp_servers=[dict(name="fixture", transport="http", url="http://127.0.0.1:8911/mcp",
                                    headers=dict(Authorization="fixture-withheld"))])
    with fake(program, "claude", **config) as host:
        actions = host.send("turn", prompt="fixture-withheld")
        spawned, = [action for action in actions if action["op"] == "spawn"]
        args = spawned["args"]
        check("fixture-withheld" not in json.dumps(args), "hidden request in launch")

        def option(key, wanted):
            compare(args.count(key), int(wanted is not None), key + " count")
            if wanted is not None:
                compare(args[args.index(key) + 1], wanted, key)

        option("--permission-mode", {"managed": "default", "auto": "auto"}.get(case, "bypassPermissions"))
        option("--model", None if case == "older" else "claude-opus-5")
        option("--name", "Tico fixture" if patch >= 76 and case != "resume" else None)
        option("--effort", "xhigh" if patch >= 38 else None)
        option("--thinking-display", "summarized" if patch >= 94 else None)
        option("--settings", json.dumps(dict(showThinkingSummaries=True)))
        compare("--fork-session" in args, case == "fork", "fork only")
        for key in ("--mcp-config", "--strict-mcp-config"):
            compare(key in args, case != "managed", "managed integration")
        scope = spawned["env"]
        compare(scope.get("TICO_FIXTURE_MCP_CONNECTION_NONBLOCKING"),
                "0" if case in ("fork", "resume") else None, "cold session MCP wait")
        compare(scope.get("TICO_FIXTURE_ENABLE_TOOL_SEARCH"), "false" if case == "managed" else "true", "search")
        compare(scope.get("TICO_FIXTURE_CLAUDE_CODE_AUTO_COMPACT_WINDOW"),
                "150000" if case == "display" else None, "compact threshold")
        if case in ("proxy", "older"):
            refusal = "API Error: 400 Claude Code 2.1.30 does not support this model; version 2.1.94 or newer is required."
            host.incoming(dict(type="result", subtype="success", is_error=True, result=refusal))
            host.send("exit", code=1)
            error, = [e for e in host.events if e["kind"] == "turn_failed"]
            compare(error.get("code"), "unsupported_version", "version refusal")
            note = error["error"]
            check(("proxy" if case == "proxy" else "Update Claude Code") in note, "version advice")
            check(note.endswith(refusal), "reported version retained")


def claude_stream(program, case):
    with fake(program, "claude", keep=True) as host:
        host.send("turn", prompt="main")
        host.events.clear()
        marker = "fixture-withheld"
        model = "claude-opus-5-5"

        def stream(kind, ms=0, parent=None, **fields):
            msg = dict(type="stream_event", parent_tool_use_id=parent, event=dict(type=kind, **fields))
            host.send("in", elapsed_ms=ms, frame=msg)

        def answer(key, *blocks, version=model, parent=None):
            msg = dict(id=key, model=version, content=blocks)
            host.incoming(dict(type="assistant", message=msg, parent_tool_use_id=parent))

        def tool(key, name, **inputs):
            return dict(type="tool_use", id=key, name=name, input=inputs)

        if case == "activity":
            start = dict(content_block=dict(type="thinking", thinking=marker))
            step = dict(delta=dict(type="thinking_delta", thinking=marker))
            stream("content_block_start", 15, **start)
            for ms in (15, 20, 200, 10014, 10015, 10016):
                stream("content_block_delta", ms, **step)
            stream("content_block_start", 10017, **start)
            stream("content_block_start", 10018, parent="child", **start)
            stream("content_block_delta", 30000, parent="child", **step)
            compare(host.events, [dict(kind="delta", delta_kind="thought", text="")] * 3, "activity")
        elif case in ("progress", "boundary", "early"):
            first = dict(type="thinking", thinking=marker)
            line = dict(type="thinking", thinking="Preparing the report")
            if case == "progress":
                for i, version in enumerate(("claude-opus-5-5", "claude-fable-5-1", "claude-haiku-6")):
                    key = "update" + str(i)
                    answer(key, first, line, tool(key, "Bash", command="ls"), version=version)
                    progress, call = host.events[-2:]
                    compare(progress, {"kind": "message", "item_id": key + ":thinking",
                                       "text": line["thinking"], "progress": True, "final": False}, "progress")
                    compare(call["kind"], "tool", "progress before call")
                host.incoming(dict(type="result", result=""))
                check(all(not e.get("final") for e in host.events), "progress became final")
            elif case == "boundary":
                for i, version in enumerate(("claude-opus-5-20251101", "claude-opus-5", "claude-sonnet-4-5")):
                    answer("old", first, line, tool("old" + str(i), "Bash"), version=version)
                answer("a", line, tool("one", "Bash"))
                answer("b", first, dict(type="thinking", thinking=" "), tool("blank", "Bash"))
                answer("c", first, line, tool("child", "Bash"), parent="subagent")
                answer("d", first, line)
                answer("e", tool("other", "Bash"))
                answer("f", first, line)
                stream("message_start", message=dict(id="g", model=model))
                stream("content_block_start", content_block=tool("other-early", "Write"))
                check(all(e["kind"] != "message" for e in host.events), "private or stale progress")
            else:
                stream("message_start", message=dict(id="update", model=model))
                answer("update", first)
                answer("update", line)
                stream("content_block_start", content_block=tool("file", "Write"))
                compare([e["kind"] for e in host.events], ["message", "tool"], "early progress order")
                compare(host.events[1]["summary"], "", "early summary")
                for _ in range(2):
                    answer("update", tool("file", "Write", file_path="notes.md", content=marker))
                compare([e.get("summary") for e in host.events], [None, "", "notes.md"], "extended once")
        else:
            for key in ("Bash", "Agent", "Task", "Monitor", "Skill"):
                stream("content_block_start", content_block=tool(key, key))
            check(not host.events, "input required first")
            if case == "labels":
                answer("a", tool("shell", "Bash", command="gh pr merge 4", path="report"))
                compare(host.events[-1]["summary"], "report", "path preferred")
                compare(host.events[-1]["outside_actions"], ["merge pull request"], "structured operation")
                answer("b", tool("skill", "Skill", skill="weekly", args=marker))
                compare(host.events[-1]["skill"], "weekly", "skill label")
                answer("c", tool("other", "Skill", skill="plugin:Other Name"))
                answer("d", tool("search", "Grep", skill="weekly", pattern=marker))
                answer("e", tool("book", "Write", notebook_path="   α  " + "β" * 119))
                compare(host.events[-1]["summary"], "α " + "β" * 117 + "…", "clip by characters")
                check(all("skill" not in e for e in host.events[2:]), "skill label scope")
            else:
                name = "mcp__sample__list"
                stream("content_block_start", content_block=tool("call", name))
                answer("update", tool("call", name, path=marker, command=marker))
                host.incoming(dict(type="user", message=dict(content=[dict(type="tool_result", tool_use_id="call")])))
                answer("late", tool("call", name, path=marker))
                compare([e["status"] for e in host.events], ["started", "completed"], "server call once")
                compare(host.events[0]["summary"], "", "server label")
        check(marker not in json.dumps(host.events), "withheld text")
        check(all("_partial" not in event for event in host.events), "private field")


def claude_exit(program, case):
    code = {"clean": 0, "crash": 7, "term": -15, "kill": -9, "forced": -15,
            "escalated": -9, "forced_error": 7, "missing": -15}[case]
    with fake(program, "claude", session_id="saved") as host:
        host.send("turn", prompt="question")
        if case == "missing":
            host.incoming(dict(type="result", is_error=True, errors=["No conversation found with session ID: saved"]))
        else:
            host.incoming(dict(type="result", result="answer"))
        host.send("eof", elapsed_ms=100)
        host.send("tick", elapsed_ms=5099)
        compare(host.signals, [], "exit grace")
        if case in ("forced", "escalated", "forced_error", "missing"):
            host.send("tick", elapsed_ms=5100)
            compare(host.signals, ["TERM"], "requested stop")
        if case == "escalated":
            host.send("tick", elapsed_ms=15100)
            compare(host.signals, ["TERM", "KILL"], "requested force")
        host.send("exit", code=code, stderr="fixture-withheld")
        ok = case in ("clean", "forced", "escalated")
        terminal, = [e for e in host.events if e["kind"] in ("turn_failed", "turn_completed")]
        compare(terminal["kind"], "turn_completed" if ok else "turn_failed", "exit outcome")
        compare([e["text"] for e in host.events if e.get("final")], ["answer"] if ok else [], "released answer")
        check("fixture-withheld" not in json.dumps(host.events), "raw exit detail")
        if case == "missing":
            check(terminal.get("missing_session"), "missing session lost on stop")
        elif not ok:
            compare(terminal["error"], "answer", "result supplies failure detail")
            compare(terminal.get("exit_code"), code if code < 0 else None, "signed exit code")
            compare(terminal.get("process_exit", False), code < 0, "signal with result")
        compare(host.send("tick", elapsed_ms=40000), [], "late kill after exit")


def claude_failure(program, case):
    with fake(program, "claude", now=1798761600) as host:
        host.send("turn", prompt="synthetic")
        result = dict(type="result", is_error=True, result="Request rejected", terminal_reason="api_error")
        code = "api_error_429"
        expected = "usage_limit"
        reset = None
        if case == "credit":
            result.update(api_error_status=402)
            code = "api_error_402"
        elif case == "balance":
            result.update(api_error_status=400, result="Credit balance is too low")
            code = "api_error_400"
        elif case == "wrapped":
            result.update(api_error_status=503, result='[429] {"type":"rate_limit_error"} (reset after 45s)')
            reset = "00:00:45"
        elif case == "busy":
            result.update(api_error_status=529)
            code = "api_error_529"
        elif case == "busy_words":
            result.update(result="Selected model is at capacity")
            code = "api_error"
        elif case == "busy_quota":
            result.update(api_error_status=429, result="Selected model is at capacity (reset after 45s)")
            reset = "00:00:45"
        elif case in ("size", "size_words"):
            result.update(result="HTTP 413 Payload Too Large (rate limited)")
            if case == "size":
                result.update(api_error_status=413)
            expected, code = "validation_error", "request_too_large"
        elif case == "version":
            result.update(api_error_status=400,
                          result="API Error: 400 Claude Code 1.2.3 does not support this model; version 2.0.3 or newer is required.")
            expected, code = "validation_error", "unsupported_version"
        elif case == "auth":
            host.incoming(dict(type="assistant", error="authentication_failed", message=dict(content=[])))
            expected, code = "permission_error", "authentication_failed"
        elif case == "wording":
            result.update(result="You have hit your usage limit")
        elif case == "rejected":
            host.incoming(dict(type="rate_limit_event", rate_limit_info=dict(status="rejected")))
        else:
            result.update(api_error_status=429)
            if case in ("empty", "errors"):
                result.update(errors=["Retry later (reset after 2m5s)"])
                if case == "empty":
                    result["result"] = ""
                reset = "00:02:05"
            elif case != "status":
                delay = {"valid": "1h 30m", "past": "0s", "distant": "300h", "unordered": "20s4m"}[case]
                result["result"] = f"Rejected (reset after {delay})"
                if case == "valid":
                    reset = "01:30:00"
        host.incoming(result)
        host.send("exit", code=1)
        error, = [e for e in host.events if e["kind"] == "turn_failed"]
        compare(error["class"], expected, "class")
        compare(error["code"], code, "code")
        compare(error["limit"], expected == "usage_limit", "quota")
        compare(error.get("retryable"), None if case == "busy_words" else expected == "usage_limit", "retry")
        compare(error.get("capacity", False), case in ("busy", "busy_words"), "capacity")
        compare(error.get("auth_rejected", False), case == "auth", "auth")
        compare(error.get("resets_at"), "2027-01-01T" + reset + "+00:00" if reset else None, "reset")


def preparation(program, case):
    if case in ("pi", "claude", "antigravity"):
        with fake(program, case, session_id="reserved") as host:
            for op in ("prepare", "prepare", "prepare_thread", "prepare_thread", "tick"):
                compare(host.send(op, elapsed_ms=70000), [], "premature local allocation")
            host.send("turn", prompt="authorized")
            check(len(host.args) == 1, "one allocation")
            if case == "antigravity":
                host.ack("initialize", agentCapabilities=dict(sessionCapabilities=dict(resume={})))
                host.ack("authenticate")
                compare(host.frames[-1]["method"], "session/resume", "local ACP record")
                compare(host.frames[-1]["params"]["sessionId"], "reserved", "ACP session")
            else:
                option = "--resume" if case == "claude" else "--session-id"
                compare(host.args[0][host.args[0].index(option) + 1], "reserved", "prepared local session")
        return
    opts = dict(session_id="saved") if case in ("resume", "mismatch", "refused", "compact", "archived") else {}
    if case == "goal":
        opts["goal"] = dict(action="set", objective="held until admission")
    if case == "skills":
        opts["skills_dir"] = "fixture"
    with fake(program, "codex", **opts) as host:
        host.send("prepare", elapsed_ms=100)
        compare(host.send("prepare"), [], "duplicate allocation")
        compare([row["method"] for row in host.frames], ["initialize"], "allocation boundary")
        if case == "queued":
            compare(host.send("prepare_thread"), [], "thread while initializing")
        host.ack("initialize")
        if case != "queued":
            compare([row["method"] for row in host.frames], ["initialize", "initialized"], "thread before grant")
            compare(host.send("tick", elapsed_ms=90000), [], "timeout without RPC")
            host.send("prepare_thread", elapsed_ms=90000)
        compare(host.send("prepare_thread"), [], "duplicate thread request")
        if case == "skills":
            host.ack("skills/extraRoots/set")
        method = "thread/resume" if "session_id" in opts else "thread/start"
        compare(host.frames[-1]["method"], method, "thread method")
        if method == "thread/resume":
            check(host.frames[-1]["params"]["excludeTurns"] is True and
                  host.frames[-1]["params"]["threadId"] == "saved", "resume parameters")
        if case == "archived":
            attempt = host.frames[-1]
            host.incoming(dict(id=attempt["id"], error=dict(message="Session saved is archived")))
            compare(host.frames[-1]["params"], dict(threadId="saved"), "unarchive session")
            host.ack("thread/unarchive")
            compare(host.frames[-1]["method"], "thread/resume", "resume after unarchive")
            compare(host.frames[-1]["params"], attempt["params"], "resume parameters after unarchive")
        rpc = host.frames[-1]["id"]
        offered = "different" if case == "mismatch" else opts.get("session_id", "new")
        before = len(host.frames)
        if case == "archived":
            host.incoming(dict(id=rpc, result={}))
        elif case == "timeout":
            compare(host.send("tick", elapsed_ms=149999), [], "early timeout")
            host.send("tick", elapsed_ms=150000)
        elif case == "refused":
            host.incoming(dict(id=rpc, error=dict(message="thread not found")))
        else:
            host.incoming(dict(id=rpc, result=dict(thread=dict(id=offered))))
        compare(host.incoming(dict(id=rpc, result=dict(thread=dict(id="stale")))), [], "stale RPC")
        compare(host.incoming(dict(method="turn/started", params=dict(threadId=offered, turn=dict(id="old")))),
                [], "stale notification")
        compare(len(host.frames), before, "prompt before admission")
        if case == "closed":
            host.send("close")
            host.send("exit", code=0)
            compare(host.events, [], "intentional close")
            return
        if case in ("lost", "mismatch", "timeout", "refused"):
            host.send("exit", code=7)
            compare([e["kind"] for e in host.events], ["turn_failed"], "single setup failure")
            return
        compare(host.events, [], "unconfirmed provisional thread")
        host.send("turn", prompt="/compact" if case == "compact" else "authorized")
        method = {"goal": "thread/goal/set", "compact": "thread/compact/start"}.get(case, "turn/start")
        compare(host.frames[-1]["method"], method, "admitted request")
        compare(host.frames[-1]["params"]["threadId"], offered, "admitted thread")
        check(len(host.frames) == before + 1 and len(host.args) == 1, "allocated twice")
        if case == "fresh":
            host.ack("turn/start", turn=dict(id="accepted"))
            compare(host.events, [], "RPC response is not confirmation")
            host.incoming(dict(method="turn/started", params=dict(threadId=offered, turn=dict(id="accepted"))))
            compare([e["session_id"] for e in host.events if e["kind"] == "thread_confirmed"],
                    [offered], "provider confirmed thread")


def acp_capabilities(program, case):
    stage = "state-test/skill-sessions/fixture"
    url = "http://127.0.0.1:8800/mcp"
    servers = [dict(name="docs", transport="http", url=url), dict(name="feed", transport="sse", url=url),
               dict(name="tico", transport="http", url=url),
               dict(name="remote", transport="http", url="https://fixture.invalid/mcp")]
    with fake(program, "antigravity", skills_dir=stage, mcp_servers=servers, session_id="saved") as host:
        host.send("turn", prompt="work")
        enabled = {case: True} if case != "none" else {}
        caps = dict(resume={})
        if case == "sse":
            caps["additionalDirectories"] = {}
        host.ack("initialize", agentCapabilities=dict(sessionCapabilities=caps, mcpCapabilities=enabled))
        host.ack("authenticate")
        request = host.frames[-1]
        compare(request["method"], "session/resume", "resume")
        params = request["params"]
        expected = [] if not enabled else [dict(type=case, name="feed" if case == "sse" else "docs",
                                              url=url, headers=[])]
        compare(params["mcpServers"], expected, "advertised transports")
        compare(params.get("additionalDirectories"), [stage] if case == "sse" else None, "advertised folders")


def acp_setup(program, case):
    marker = "fixture-withheld-only"
    plan = case in ("plan", "network", "refresh")
    with fake(program, "antigravity", synthetic_acp_plan=plan, redact_values=[marker], now=1798761600) as host:
        host.send("turn", prompt="work")
        host.ack("initialize", agentInfo=dict(version="1.5.0"))
        auth = host.frames[-1]
        compare(auth["method"], "authenticate", "authenticate")
        absent = dict(code=-32000, message="Authentication required")
        error = dict(code=-32603, message="Internal error", data=dict(marker=marker))
        if case == "network":
            error = dict(absent, data=dict(detail="oauth lookup failed, no such host", marker=marker))
        if case == "refresh":
            error = dict(absent, message="token refresh failed, connection refused")
        if case == "plan":
            error = absent
        if plan:
            host.incoming(dict(id=auth["id"], error=error))
        else:
            host.incoming(dict(id=auth["id"], error=absent))
            request = host.frames[-1]
            compare(request["method"], "session/new", "ask local session")
            if case in ("question", "counts", "local"):
                host.ack("session/new", sessionId="demo")
                first = host.frames[-1]
                compare(first["method"], "session/prompt", "local session accepted")
                if case == "question":
                    title = "ab " * 164 + marker + " again" * 25
                    host.incoming(dict(method="session/request_permission", id=71, params=dict(
                        sessionId="demo", toolCall=dict(toolCallId="interaction_1", title=title))))
                    compare(host.frames[-1]["result"]["outcome"]["outcome"], "cancelled", "cancelled question")
                if case == "counts":
                    host.send("steer", prompt="next")
                    host.incoming(dict(id=first["id"], result=dict(usage=dict(inputTokens=" 12 ",
                                      outputTokens=True, cachedReadTokens="-3"))))
                    host.ack("session/prompt", stopReason="end_turn",
                             usage=dict(inputTokens="5", outputTokens=2.0, cachedReadTokens=True, cachedWriteTokens=11))
                    tokens, = [e for e in host.events if e["kind"] == "tokens"]
                    compare((tokens["input"], tokens["output"], tokens["cached"]), (18, 3, 1), "mixed counters")
                else:
                    host.incoming(dict(id=first["id"], result=dict(stopReason="end_turn")))
                if case == "question":
                    lines = [e["text"] for e in host.events if e["kind"] in ("delta", "message")]
                    compare(len(lines), 2, "stream and answer")
                    for line in lines:
                        check("fixture-" not in line and "••••" in line and "ab " * 164 in line and
                              len(line) < 700, "redact before clipping")
                check(any(e["kind"] == "turn_completed" for e in host.events), "local success")
                return
            if case == "browser":
                error["message"] = "No browser is available here"
            if case == "quota":
                error["data"].update(reason="QUOTA_EXHAUSTED", quotaResetDelay="1m0s")
            if case == "unauthenticated":
                error["data"].update(status="UNAUTHENTICATED")
            if case == "transport":
                error["message"] = "MCP server failed, connection refused"
            host.incoming(dict(id=request["id"], error=error))
        check(not any(f.get("method") == "session/prompt" for f in host.frames), "prompt after refusal")
        check(marker not in json.dumps(host.events), "private data escaped")
        failed, = [e for e in host.events if e["kind"] == "turn_failed"]
        compare(failed["limit"], case == "quota", "quota only")
        if case == "quota":
            compare(failed["resets_at"], "2027-01-01T00:01:00+00:00", "embedded reset")
        elif case in ("network", "refresh"):
            compare(failed.get("class"), "transport_error", "network")
            check(not failed.get("auth_rejected"), "login untouched")
        elif case == "transport":
            check("MCP server failed" in failed["error"] and not failed.get("auth_rejected"), "MCP refusal")
        else:
            compare(failed.get("class"), "permission_error", "sign in")
            if case in ("plan", "browser"):
                check(failed.get("auth_rejected") and not failed["retryable"], "sign-in hold")


def acp_events(program, case):
    now = 1800000000
    with fake(program, "antigravity", now=now) as host:
        host.send("turn", prompt="test")
        host.ack("initialize")
        host.ack("authenticate")
        host.ack("session/new", sessionId="Upper-ID")

        def update(kind, **fields):
            host.incoming(dict(method="session/update", params=dict(
                sessionId="Upper-ID", update=dict(sessionUpdate=kind, **fields))))

        def chunk(body):
            update("agent_message_chunk", content=dict(type="text", text=body))

        claimed = "⚠ Individual quota reached. Resets in 30h0m0s."
        warning = "⚠ Weekly quota reached. Resets in 4m42s."
        if case == "message":
            chunk("first")
            for text, key in ((" part", "one"), (" continues", "one"), ("second", "two"), (" part", "two")):
                update("agent_message_chunk", messageId=key, content=dict(type="text", text=text))
            host.ack("session/prompt", stopReason="end_turn")
            compare([e["text"] for e in host.events if e["kind"] == "delta"],
                    ["first", " part", " continues", "\n\nsecond", " part"], "message boundaries")
            compare([e["text"] for e in host.events if e["kind"] == "message"], ["second part"], "latest reply")
            return
        plain = {
            "quoted": ["Provider said: ", claimed, " But here is my answer."],
            "ordinary": ["⚠ The quota on this project looks low."],
            "long": [claimed + "x" * 2048],
            "noicon": ["Individual quota reached. Resets in 30h0m0s."],
        }
        if case in plain:
            for text in plain[case]:
                chunk(text)
        elif case in ("notice", "warning"):
            chunk(warning if case == "warning" else claimed)
            chunk("\n")
        elif case in ("tool", "update"):
            chunk("checking")
            for _ in range(2):
                update("tool_call_update", toolCallId="only", status="completed")
            tools = [e for e in host.events if e["kind"] == "tool"]
            compare(tools, [dict(kind="tool", tool="tool", item_id="only", status="started")], "tool once")
            if case == "tool":
                chunk("all ")
                chunk("done")
        else:
            chunk("partial")
        frame = host.frames[-1]
        failures = {
            "structured": 'RESOURCE_EXHAUSTED (code 429): {"quotaResetDelay":"0s", "retryDelay":"4001ms"}',
            "outside": "Error 429 quotaResetDelay:198h",
            "suffix": "Error 429 quotaResetDelay:1h23x",
            "auth": "UNAUTHENTICATED (code 401)",
            "capacity": "Error 429 model at capacity",
        }
        if case in failures:
            host.incoming(dict(id=frame["id"], error=dict(message=failures[case])))
        elif case == "empty":
            host.incoming(dict(id=frame["id"], result=None))
        else:
            reason = {"update": "refusal", "length": "max_tokens", "requests": "max_turn_requests"}
            host.ack("session/prompt", stopReason=reason.get(case, "end_turn"))
        replies = [e["text"] for e in host.events if e["kind"] == "message"]
        if case in plain or case == "tool":
            compare(replies, ["all done" if case == "tool" else "".join(plain[case])], "final message")
            if case == "quoted":
                compare([e["text"] for e in host.events if e["kind"] == "delta"], plain[case], "notice pieces")
            return
        compare(replies, [], "no answer on failure")
        failure, = [e for e in host.events if e["kind"] == "turn_failed"]
        if case in ("empty", "length", "requests"):
            check(not failure["limit"], "truncation not quota")
            return
        expected = {"auth": "api_error_401", "capacity": "api_error_529"}.get(case, "api_error_429")
        compare(failure["code"], expected, "failure code")
        compare(failure["limit"], case != "auth", "failure quota")
        offsets = {"notice": 30 * 3600, "warning": 282, "structured": 5}
        if case in offsets:
            compare(datetime.fromisoformat(failure["resets_at"]).timestamp(), float(now + offsets[case]), "reset delay")
        else:
            check("resets_at" not in failure, "invalid reset delay")
        if case in ("notice", "warning"):
            check("quota reached" not in json.dumps(host.events), "notice leaked")


def acp_exit(program, case):
    with fake(program, "antigravity", supervised=True, now=1798761600) as host:
        host.send("turn", prompt="test")
        host.ack("initialize")
        host.ack("authenticate")
        host.ack("session/new", sessionId="active")
        stamp = {"past": "2026-12-30T09:00:00Z", "distant": "2027-02-01T12:00:00Z",
                 "invalid": "2027-01-32T00:00:00Z"}.get(case, "2027-01-01T00:30:00.001Z")
        values = dict(quotaResetTimeStamp=stamp, quotaResetDelay="20m", retryDelay="42s",
                      private="fixture-withheld")
        quota = "Error: RESOURCE_EXHAUSTED (code 429): Quota exhausted"
        auth = "Error: Error 401, Message: Sign in, Status: UNAUTHENTICATED"
        if case == "quota":
            host.send("in", line=quota)
            raw = json.dumps(values, indent=2)
        elif case == "latest":
            raw = quota + "\n" + auth
        elif case == "capacity":
            raw = "Error: RESOURCE_EXHAUSTED (code 429): Model at capacity.\n" + json.dumps(values)
        elif case == "external":
            raw = "mcp-server: RESOURCE_EXHAUSTED (code 429): Quota exhausted"
        elif case == "other":
            raw = auth + "\nError: UNAVAILABLE (code 503): failed"
        else:
            raw = quota + "\n" + json.dumps(values)
        host.send("exit", code=1, stderr=raw)
        failure, = [r for r in host.events if r["kind"] == "turn_failed"]
        check(failure.get("process_exit") and "fixture-withheld" not in json.dumps(host.events), "child detail")
        if case in ("other", "external"):
            check("code" not in failure and not failure["limit"], "ignore unanchored or irrelevant codes")
        elif case == "latest":
            check(failure["code"] == "api_error_401" and not failure["limit"], "last anchored status")
        elif case == "capacity":
            check(failure["code"] == "api_error_529" and failure["capacity"] and "resets_at" not in failure,
                  "do not hold login for temporary capacity")
        else:
            reset = "2027-01-01T00:30:01Z" if case == "quota" else "2027-01-01T00:20:00+00:00"
            check(failure["code"] == "api_error_429" and failure["limit"], "structured quota")
            compare(failure["resets_at"], reset, "reset precedence")


def acp_late(program, case):
    mask = "synthetic-prior-marker"
    with fake(program, "antigravity", keep=True) as host:
        host.send("turn", prompt="test")
        host.ack("initialize")
        host.ack("authenticate")
        host.ack("session/new", sessionId="root")
        host.ack("session/prompt", stopReason="end_turn")
        host.send("park", elapsed_ms=1, wake=case != "disabled", masks=[mask])
        host.events.clear()

        def update(now, tag, text=""):
            return host.send("in", elapsed_ms=now, frame=dict(method="session/update", params=dict(
                sessionId="root", update=dict(sessionUpdate=tag, content=dict(type="text", text=text)))))

        def ask(owner, key=1):
            return host.incoming(dict(method="session/request_permission", id=key, params=dict(
                sessionId=owner, toolCall=dict(title="" if case == "untitled" else "ask " + mask),
                options=[dict(optionId="once", kind="allow_once")])))

        if case in ("disabled", "stale"):
            ask("other" if case == "stale" else "root")
            compare(host.frames[-1]["result"]["outcome"], dict(outcome="cancelled"), "idle refusal")
            compare(host.send("tick", elapsed_ms=21000), [], "no wake")
            return
        asking = case in ("permission", "talking", "untitled", "unheard", "after")
        if asking:
            compare(ask("root"), [], "held permission")
        if case != "untitled":
            update(100, "agent_message_chunk", "reply " + mask)
            if case == "bounded":
                update(199, "agent_message_chunk", " x" * 4500)
            if case not in ("talking", "quiet", "cut"):
                update(200, "usage_update")
        if case == "talking":
            update(1999, "agent_message_chunk", " later")
        expected = "reply ••••"
        prefix = ""
        if case == "cut":
            prefix = expected
        else:
            due = 2001 if asking else 20100 if case == "quiet" else 2200
            compare(host.send("tick", elapsed_ms=due - 1), [], "wake deadline")
            wake, = host.send("tick", elapsed_ms=due)
            compare(wake["op"], "late", "late wake")
            if case == "bounded":
                expected = (expected + " x" * 4500)[:6000]
            if case == "talking":
                expected += " later"
            if case == "untitled":
                expected = ""
            compare(wake["text"], expected, "wake words")
            title = "an action it gave no name" if case == "untitled" else "ask ••••"
            compare(wake["asked"], [title] if asking else [], "question titles")
            if case == "unheard":
                host.send("unheard")
                ask("root", 2)
                compare([e["result"]["outcome"] for e in host.frames[-2:]], [dict(outcome="cancelled")] * 2,
                        "held and new requests refused")
                return
            if case == "after":
                update(due + 1, "agent_message_chunk", "after synthetic-")
                update(due + 2, "agent_message_chunk", "prior-marker")
                update(due + 3, "usage_update")
                prefix = "after ••••"
            compare(host.send("tick", elapsed_ms=due + 30000), [], "one wake per keep")
        previous = len(host.frames)
        host.send("turn", prompt="second")
        frames = host.frames[previous:]
        compare(len(frames), 2 if asking else 1, "input count")
        if asking:
            compare(frames[0]["result"]["outcome"], dict(outcome="selected", optionId="once"),
                    "permission at handoff")
        compare(frames[-1]["method"], "session/prompt", "resumed")
        update(5, "agent_message_chunk", "two")
        host.ack("session/prompt", stopReason="end_turn")
        compare([e["text"] for e in host.events if e["kind"] == "message"],
                [prefix + "\n\ntwo" if prefix else "two"], "late paragraph")


def acp_work(program, case):
    with fake(program, "antigravity", keep=True) as host:
        host.send("turn", prompt="test")
        host.ack("initialize")
        host.ack("authenticate")
        host.ack("session/new", sessionId="root")

        def update(tag, owner="root", **fields):
            host.incoming(dict(method="session/update", params=dict(
                sessionId=owner, update=dict(sessionUpdate=tag, **fields))))

        def open_prompt():
            check(not any(e["kind"] in ("turn_completed", "turn_failed", "tokens") for e in host.events),
                  "early settlement")

        def done(count=1):
            compare(sum(e["kind"] == "turn_completed" for e in host.events), count, "settlement")
            compare([e["total"] for e in host.events if e["kind"] == "tokens"], [14], "usage once")

        host.send("tick", elapsed_ms=1)
        if case == "schedule":
            update("tool_call", toolCallId="wake", title="Running schedule", status="in_progress")
        else:
            update("tool_call", toolCallId="wake", title="run_command", kind="execute",
                   rawInput=dict(IsDaemon=case == "daemon"), status="in_progress")
        host.ack("session/prompt", stopReason="end_turn", usage=dict(inputTokens=11, outputTokens=3))
        if case == "daemon":
            done()
            return
        open_prompt()
        update("tool_call_update", "other", toolCallId="wake", status="completed")
        host.send("tick", elapsed_ms=1800000)
        open_prompt()
        if case in ("timeout", "past"):
            host.send("tick", elapsed_ms=1800001)
            done()
            if case == "past":
                host.send("turn", prompt="next")
                host.ack("session/prompt", stopReason="end_turn")
                done(2)
            return
        if case == "interrupt":
            host.send("interrupt")
            compare(host.frames[-1]["method"], "session/cancel", "cancel during hold")
            done()
            check(any(e.get("status") == "interrupted" for e in host.events), "cancelled")
            return
        if case == "exit":
            host.send("exit", code=1)
            compare([e["kind"] for e in host.events if e["kind"] in ("tokens", "turn_failed")],
                    ["tokens", "turn_failed"], "held usage on close")
            return
        if case == "schedule":
            host.send("tick", elapsed_ms=3600000)
            open_prompt()
        update("tool_call_update", toolCallId="wake", status="completed")
        if case == "settle":
            update("usage_update")
            host.send("tick", elapsed_ms=1809999)
            open_prompt()
            host.send("tick", elapsed_ms=1810000)
            done()
            return
        update("agent_message_chunk", content=dict(type="text", text="late answer"))
        if case == "quiet":
            host.send("tick", elapsed_ms=1919999)
            open_prompt()
            host.send("tick", elapsed_ms=1920000)
        else:
            update("usage_update")
        done()
        compare([e["text"] for e in host.events if e["kind"] == "message"], ["late answer"], "held answer")


def acp_child(program, case):
    with fake(program, "antigravity", home="state-acp", supervised=True, synthetic_acp_children=True) as host:
        home = host.folder / "state-acp"
        home.mkdir(mode=0o700)
        host.send("turn", prompt="test")
        host.ack("initialize")
        host.ack("authenticate")
        host.ack("session/new", sessionId="root")

        def update(tag, **fields):
            host.incoming(dict(method="session/update", params=dict(
                sessionId="root", update=dict(sessionUpdate=tag, **fields))))

        swarm = case in ("roster", "full", "absent", "named", "list", "post")
        call = "swarm:kid" if swarm else "launch"
        fixture = home / "fixture-agy-root.json"
        sent = dict(sender="root", sourceMetadata=dict(tool=dict(
            toolCall=dict(name="invoke_subagent", id="other" if case == "foreign" else call))))
        kid = dict(conversationId="kid", state="SUBAGENT_STATE_ALIVE", messages=[sent])
        rows = dict(children=dict(kid=kid), messages=[dict(sender="system")])

        def publish():
            fixture.write_text(json.dumps(rows))
            fixture.chmod(0o600)

        fields = dict(title="Running start_subagent" if case == "start" else "Run invoke_subagent", kind="other")
        if swarm:
            fields.update(title="Run post_message" if case == "post" else "Run swarm",
                          rawInput=dict(action="list" if case == "list" else "Add"))
            rows.update(members=dict(bot=dict(conversation_id="kid", phase="WORKING")), messages=[dict(sender="kid")])
        if case == "absent":
            del rows["messages"]
        if case == "full":
            rows["messages"] *= 257
        if case == "named":
            fields = dict(_meta=dict(antigravity=dict(swarm=dict(tool="swarm", action="add"))))
        if case == "external":
            fields["_meta"] = dict(is_mcp_tool_call=True)
        if case == "execute":
            fields["kind"] = "execute"
        if case == "reported":
            rows["messages"].append(dict(sender="system", sourceMetadata=dict(conversationId="kid")))
        if case == "link":
            fixture.symlink_to(home / "other")
        publish()
        host.send("tick", elapsed_ms=1)
        update("tool_call", toolCallId=call, status="in_progress", **fields)
        update("tool_call_update", toolCallId=call, status="failed" if case == "failed" else "completed")
        host.send("tick", elapsed_ms=900001)
        if case in ("failed", "external", "execute", "list", "post"):
            compare(sum(e["kind"] == "turn_failed" for e in host.events), 1, "ordinary silence deadline")
            return
        check(not host.signals, "active child silence")
        host.ack("session/prompt", stopReason="end_turn")
        if case not in ("reported", "link", "foreign"):
            host.send("tick", elapsed_ms=2700001)
            check(not any(e["kind"] == "turn_completed" for e in host.events), "child still working")
            if swarm:
                rows["members"]["bot"].update(wake_mode="mentions")
            else:
                rows["messages"].append(dict(sender="system", sourceMetadata=dict(conversationId="kid")))
            publish()
            update("agent_message_chunk", content=dict(type="text", text="child done"))
            host.send("tick", elapsed_ms=2705001)
            update("usage_update")
            compare([e["text"] for e in host.events if e["kind"] == "message"], ["child done"], "child answer")
        compare(sum(e["kind"] == "turn_completed" for e in host.events), 1, "prompt complete")


def acp_timeout(program, case):
    thread = str(uuid4())
    with fake(program, "antigravity", supervised=True, thread_id=thread, session_id=thread) as host:
        folder = host.folder / "acp-threads"
        folder.mkdir(mode=0o700)
        receipt = folder / (thread + ".json")
        saved = dict(conversation_id="remote")
        receipt.write_text(json.dumps(saved))
        receipt.chmod(0o600)
        host.send("turn", prompt="short", require_existing=case == "strict",
                  acp_replacement="" if case == "nohistory" else "everything")
        host.send("tick", elapsed_ms=10)
        if case == "initialize":
            compare(host.send("tick", elapsed_ms=120009), [], "early startup timeout")
            host.send("tick", elapsed_ms=120010)
        else:
            host.ack("initialize", agentCapabilities=dict(sessionCapabilities=dict(resume={})))
            host.ack("authenticate")
            previous = host.frames[-1]
            compare(previous["method"], "session/resume", "active setup")
            compare(host.send("tick", elapsed_ms=90009), [], "early resume timeout")
            if case in ("silence", "tool", "question", "permission", "foreign"):
                host.ack("session/resume", sessionId="remote", configOptions=acp_choices())
                def update(kind, **values):
                    host.incoming(dict(method="session/update", params=dict(
                        sessionId="remote", update=dict(sessionUpdate=kind, **values))))
                if case == "tool":
                    update("tool_call", toolCallId="one", status="in_progress")
                    compare(host.send("tick", elapsed_ms=2200000), [], "running tool held")
                    update("tool_call_update", toolCallId="one", status="completed")
                    end = 3100000
                elif case in ("question", "permission", "foreign"):
                    compare(host.send("tick", elapsed_ms=990008), [], "quiet before client request")
                    method = "session/elicitation" if case == "question" else "session/request_permission"
                    params = dict(sessionId="other" if case == "foreign" else "remote", message="synthetic",
                                  options=[dict(kind="allow_once", optionId="one")])
                    host.incoming(dict(id="ask", method=method, params=params))
                    response = host.frames[-1]
                    compare(response.get("id"), "ask", "client request response")
                    if case == "question":
                        compare(response["result"]["action"], "cancel", "unattended question")
                    else:
                        compare(response["result"]["outcome"]["outcome"],
                                "cancelled" if case == "foreign" else "selected", "permission scope")
                    end = 1890008
                else:
                    end = 990009
                compare(host.send("tick", elapsed_ms=end - 1), [], "early prompt timeout")
                host.incoming(dict(method="session/update", params=dict(
                    sessionId="other", update=dict(sessionUpdate="agent_message_chunk",
                        content=dict(type="text", text="ignored")))))
                update("session_info_update")
                host.send("tick", elapsed_ms=end)
            else:
                host.send("tick", elapsed_ms=90010)
                if case != "strict":
                    compare(host.frames[-1]["method"], "session/new", "recovery")
                    compare(host.incoming(dict(id=previous["id"], result=dict(sessionId="remote"))),
                            [], "late resume")
                    host.ack("session/new", sessionId="other")
                    sent = host.frames[-1]
                    compare(sent["method"], "session/prompt", "one prompt")
                    compare(sent["params"]["prompt"][0]["text"],
                            "short" if case == "nohistory" else "everything", "history prompt")
                    if case == "denied":
                        host.incoming(dict(id=sent["id"], error=dict(message="declined")))
                    else:
                        host.ack("session/prompt", stopReason="end_turn")
                        expected = dict(conversation_id="other")
                        if case == "nohistory":
                            expected["needs_history"] = True
                        compare(json.loads(receipt.read_text()), expected, "history receipt")
                        return
        check(any(e["kind"] == "turn_failed" for e in host.events), "timeout failure")
        if case == "strict":
            check(not any(f["method"] in ("session/new", "session/prompt") for f in host.frames),
                  "strict session replaced")
        compare(json.loads(receipt.read_text()), saved, "failed turn moved conversation")


def acp_records(program, case):
    thread = str(uuid4())
    resume = case in ("missing", "malformed", "symlink", "resumed", "mismatch", "denied")
    with fake(program, "antigravity", supervised=True, thread_id=thread,
              session_id=thread if resume else "") as host:
        root = host.folder / "acp-threads"
        receipt = root / (thread + ".json")
        body = json.dumps(dict(conversation_id="remote"))
        if resume and case != "missing":
            root.mkdir(mode=0o700)
            if case == "symlink":
                target = host.folder / "other"
                target.write_text(body)
                target.chmod(0o600)
                receipt.symlink_to(target)
            else:
                receipt.write_text("{" if case == "malformed" else body)
                receipt.chmod(0o600)
        host.send("prepare")
        host.send("prepare_thread")
        check(not host.args and not host.frames, "ACP allocation before grant")
        if case in ("missing", "malformed", "symlink"):
            compare([e["kind"] for e in host.events], ["turn_failed"], "unusable local ACP receipt")
            return
        host.send("turn", prompt="authorized")
        host.ack("initialize", agentCapabilities=dict(sessionCapabilities=dict(resume={})))
        host.ack("authenticate")
        if resume:
            compare(host.frames[-1]["params"]["sessionId"], "remote", "saved conversation")
            host.ack("session/resume", sessionId="other" if case == "mismatch" else "remote",
                     configOptions=acp_choices())
        else:
            host.ack("session/new", sessionId="invalid/identifier" if case == "invalid" else "remote")
        if case in ("mismatch", "invalid"):
            check(not any(row["method"] == "session/prompt" for row in host.frames), "unconfirmed ACP prompt")
            check(receipt.read_text() == body if resume else not receipt.exists(), "refusal changed mapping")
            return
        compare(host.frames[-1]["method"], "session/prompt", "active ACP prompt")
        if not resume:
            check(not receipt.exists(), "new receipt without work")
        if case in ("text", "tool"):
            update = dict(sessionUpdate="tool_call", toolCallId="fixture") if case == "tool" else dict(
                sessionUpdate="agent_message_chunk", content=dict(type="text", text="ok"))
            host.incoming(dict(method="session/update", params=dict(sessionId="remote", update=update)))
            host.incoming(dict(id=host.frames[-1]["id"], error=dict(message="declined")))
        elif case in ("refused", "denied"):
            host.incoming(dict(id=host.frames[-1]["id"], error=dict(message="declined")))
            check(receipt.read_text() == body if resume else not receipt.exists(), "refusal changed conversation")
            return
        else:
            host.ack("session/prompt", stopReason="end_turn")
        compare(json.loads(receipt.read_text()), dict(conversation_id="remote"), "confirmed receipt")


def main(program, fixtures=None):
    program = str(Path(program).resolve())
    cases = [(p, session, p) for p in ("pi", "antigravity", "codex", "claude")]
    cases += [("codex/" + k, codex_retry, k) for k in ("recovery", "deadline", "quota", "capacity")]
    cases += [("pi/" + k, pi_controls, k) for k in ("compact", "automatic", "clear_timeout", "queue")]
    cases += [("pi/stream/" + k, pi_stream, k) for k in
              ("partial", "empty", "tool", "trailing", "usage", "late_abort", "stop")]
    cases += [("pi/files/" + k, pi_files, k) for k in ("router", "gateway", "invalid", "remote", "link")]
    cases += [("pi/input/" + k, pi_pending, k) for k in
              ("newer", "compact", "malformed", "array", "accepted", "returned", "cancel", "refused",
               "wrong", "deadline", "clear_timeout", "loss", "loss_settled")]
    cases += [("acp/" + k, acp_steer, k) for k in ("1.4.9", "v1.5.0", "agy_acp_server_2.0.1")]
    cases += [(p + "/native_goal", native_goals, p) for p in ("claude", "codex")]
    cases += [("claude/goal_log/" + k, claude_goal_log, k) for k in ("partial", "prior", "oversize", "symlink")]
    cases += [("claude/steer/" + k, claude_steer, k) for k in ("launch_first", "update_first", "plain", "task_id")]
    cases += [("claude/held/" + k, claude_held, k) for k in ("ambient", "awaited", "follow", "ordinary")]
    cases += [("claude/stream/" + k, claude_stream, k) for k in
              ("activity", "progress", "boundary", "early", "labels", "server")]
    cases += [("claude/flags/" + k, claude_flags, k) for k in
              ("wrapper", "older", "effort", "name", "display", "resume", "fork", "managed", "auto", "proxy")]
    cases += [("claude/quota/" + k, claude_quota, k) for k in
              ("active", "using", "allowed", "warning", "rejected", "stream", "resume", "stop",
               "embedded", "synthetic", "nested", "preamble", "quoted")]
    cases += [("claude/windows/" + k, claude_windows, k) for k in
              ("dual", "odd", "week", "warning", "both", "fill", "zero", "unknown", "older",
               "negative", "large", "string", "null")]
    cases += [("claude/exit/" + k, claude_exit, k) for k in
              ("clean", "crash", "term", "kill", "forced", "escalated", "forced_error", "missing")]
    cases += [("claude/receipt/" + k, claude_receipts, k) for k in
              ("stop", "timeout", "exit", "repeat", "pair", "bare", "goal", "single")]
    cases += [("native_controls/" + k, native_controls, k) for k in
              ("antigravity", "pi", "pi_command", "custom", "compact", "ordinary", "unknown", "unsupported",
               "managed", "review", "missing", "other_refusal")]
    cases += [("goal_clear/" + k, goal_clear, k) for k in
              ("active", "blocked", "changed", "absent", "race", "usageLimited", "interrupted",
               "error", "unknown", "timeout")]
    cases += [(p + "/skills", skill_root, p) for p in ("claude", "codex", "pi", "antigravity")]
    cases += [("codex/compact/" + k, codex_compact, k) for k in
              ("early", "item", "interrupted", "timeout", "exit")]
    cases += [("codex/terminals/" + k, codex_terminals, k) for k in
              ("empty", "settled", "paged", "loop", "unclaimed", "failed", "raced", "timeout", "exit", "refused", "malformed")]
    cases += [("codex/context/" + (k or "unknown"), codex_context, k) for k in
              ("", "0.170.2", "0.171.0", "1.0.0")]
    cases += [("codex/options/" + k, codex_options, k) for k in
              ("fresh", "resume", "unknown", "default", "blocked", "skills")]
    cases += [("codex/sign-in/" + k, codex_refusal, k) for k in
              ("plain", "changed", "already", "routing", "timeout", "initial", "stalled", "status")]
    cases += [("claude/meter/" + k, claude_meter, k) for k in
              ("new", "resumed", "fork", "unknown", "decreased", "unsettled", "cut", "compact")]
    cases += [("claude/saved-cost/" + k, claude_saved_cost, k) for k in
              ("split", "huge", "far", "eof", "fork", "absent", "decrease", "malformed", "not_numeric",
               "missing", "public", "symlink")]
    cases += [("claude/failure/" + k, claude_failure, k) for k in
              ("credit", "balance", "wrapped", "busy", "busy_words", "busy_quota", "size", "size_words", "version", "auth", "wording",
               "rejected", "empty", "errors", "status", "valid", "past", "distant", "unordered")]
    cases += [("prepare/" + k, preparation, k) for k in
              ("pi", "claude", "antigravity", "fresh", "resume", "goal", "compact", "skills", "queued",
               "mismatch", "refused", "lost", "timeout", "closed", "archived")]
    cases += [("acp/receipt/" + k, acp_records, k) for k in
              ("text", "tool", "success", "refused", "resumed", "invalid", "mismatch", "missing", "malformed", "symlink", "denied")]
    cases += [(k + "/permissions", permissions, k) for k in ("codex", "antigravity")]
    cases += [("acp/config/" + k, acp_config, k) for k in
              ("load", "resume", "unsupported", "wrong", "missing", "refused", "bare")]
    cases += [("acp/model/" + k, acp_model, k) for k in
              ("group", "legacy", "future", "default", "combined", "missing", "unlisted", "invalid")]
    cases += [("acp/setup/" + k, acp_setup, k) for k in
              ("plan", "browser", "network", "refresh", "transport", "local", "quota", "unauthenticated",
               "counts", "question")]
    cases += [("acp/capabilities/" + k, acp_capabilities, k) for k in ("none", "http", "sse")]
    cases += [("acp/timeout/" + k, acp_timeout, k) for k in
              ("initialize", "strict", "move", "nohistory", "denied", "silence", "tool", "permission", "question", "foreign")]
    cases += [("acp/work/" + k, acp_work, k) for k in
              ("command", "schedule", "daemon", "timeout", "past", "settle", "quiet", "interrupt", "exit")]
    cases += [("acp/late/" + k, acp_late, k) for k in
              ("ordinary", "quiet", "cut", "after", "talking", "untitled", "unheard", "permission",
               "disabled", "stale", "bounded")]
    cases += [("acp/exit/" + k, acp_exit, k) for k in
              ("quota", "past", "distant", "invalid", "latest", "capacity", "external", "other")]
    cases += [("acp/child/" + k, acp_child, k) for k in
              ("invoke", "start", "failed", "external", "execute", "foreign", "reported", "link", "roster",
               "full", "absent", "named", "list", "post")]
    cases += [("acp/events/" + k, acp_events, k) for k in
              ("empty", "length", "requests", "tool", "update", "message", "quoted", "noicon", "long", "ordinary", "notice",
               "warning", "structured", "outside", "suffix", "auth", "capacity")]
    cases += [("codex/child/" + k, child_retry, k) for k in ("deadline", "recovered", "completed")]
    cases += [("pi/protocol/" + k, pi_protocol, k) for k in
              ("extension", "handled", "refused", "edge", "rate_limited", "cap_reached", "out_of_credit",
               "unknown_key", "revoked_key", "unknown_model", "no_route", "unsupported_field", "bad_request",
               "upstream_refused", "upstream_unavailable")]
    cases += [("replay/rules", replay_rules, None)]
    cases += [("replay/frames/" + k, replay_frames, k) for k in ("claude", "codex/start", "codex/resume")]
    if fixtures is not None:
        base = Path(fixtures)
        recorded = sorted(base.glob("*/replay/*/input.json"))
        snapshots = sorted(base.glob("*/*.expected.json"))
        check(len(recorded) == 10 and len(snapshots) == 14, "incomplete reference corpus")
        names = tuple(f"{p.parts[-4]}/{p.parts[-2]}" for p in recorded)
        check(names == controls.RECORDED, "reference recordings")
        cases += [(name + "/recovery-shell-events", shell_events, (name, base / "recovery-shell-events.json"))
                  for name in ("codex", "claude")]
        cases += [(str(p.parent.relative_to(base)), replay, p.parent) for p in recorded]
        cases += [("replay/fixture/" + n, replay_fixture, p.parent) for n, p in zip(names, recorded)]
        cases += [("replay/strict/" + n, strict_replay, p.parent) for n, p in zip(names, recorded)]
        for name in ("claude/steer-mid-turn", "codex/limit-notice"):
            provider, scenario = name.split("/")
            source = base / provider / "replay" / scenario
            cases += [(f"replay/{'strict-' if strict else ''}altered/{provider}/{k}", replay_altered,
                       (source, k, strict))
                      for strict in (False, True) for k in ("fresh", *controls.ALTERED[provider])]
        cases += [("replay/strict-altered/codex/number", replay_altered,
                   (base / "codex/replay/limit-notice", "number", True))]
        cases += [(str(p.relative_to(base)), legacy, p.with_suffix("").with_suffix(".jsonl")) for p in snapshots]
    else:
        print("SKIP reference corpus (fixtures directory omitted)")
    failures = 0
    for label, test, data in cases:
        try:
            test(program, data)
        except Exception as error:
            failures += 1
            print("FAIL", label, str(error) if isinstance(error, Mismatch) else type(error).__name__)
        else:
            print("PASS", label)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
