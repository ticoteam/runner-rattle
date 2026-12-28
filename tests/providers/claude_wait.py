"""Background wait of an answered Claude turn, on the synthetic protocol.

Commands are descriptions only. This test starts no provider and no watch.
"""
from pathlib import Path
import json
import sys

from replay import Mismatch, check, compare, fake

SHELL = dict(task_id="job", task_type="local_bash", description="Sample checks")
AGENT = dict(task_id="helper", task_type="local_agent", description="Sample helper")


def tasks(host, at, *rows):
    host.send("in", elapsed_ms=at, frame=dict(type="system", subtype="background_tasks_changed", tasks=rows))


def result(host, at, text="ready"):
    host.send("in", elapsed_ms=at, frame=dict(type="result", subtype="success", result=text))


def waits(host):
    return [e for e in host.events if e["kind"] == "diagnostic" and "background_wait" in e]


def outcomes(host):
    return [e for e in host.events if e["kind"] in ("turn_completed", "turn_failed")]


def quiet(host, at, where):
    compare(host.send("tick", elapsed_ms=at), [], where)
    compare((host.closed, host.signals, outcomes(host)), (0, [], []), where)


def ended(host, at, seconds, commands=1, answer="ready"):
    """The turn ends at `at`, refuses a follow-up, and completes on exit."""
    quiet(host, at - 1, "ended before the limit")
    host.send("tick", elapsed_ms=at)
    compare((host.closed, host.signals), (1, ["KILL"]), "requested end")
    note, = waits(host)
    wait = note["background_wait"]
    compare([wait[k] for k in ("waited_s", "commands", "kept")], [seconds, commands, 0], "wait report")
    compare(outcomes(host), [], "completed before exit")
    sent = len(host.frames)
    actions = host.send("steer", prompt="late", expect_refusal=True)
    compare([a["op"] for a in actions], ["error"], "late follow-up")
    compare(len(host.frames), sent, "late follow-up written")
    compare(host.send("tick", elapsed_ms=at + 60000), [], "second end")
    host.send("exit", code=-9)
    last, = outcomes(host)
    compare((last["kind"], last.get("status")), ("turn_completed", "completed"), "outcome")
    compare([e["text"] for e in host.events if e.get("final")], [answer], "released answer")
    return note


def bounded(program, case):
    options = dict(default={}, text=dict(background_wait_s=" 2 "), number=dict(background_wait_s=2),
                   monitor=dict(background_wait_s=2), kept=dict(background_wait_s=2, keep=True))[case]
    seconds = 300 if case == "default" else 2
    with fake(program, "claude", **options) as host:
        host.send("turn", prompt="begin")
        rows = [SHELL]
        if case == "monitor":
            rows += [dict(task_id="watch", task_type="monitor", description="Sample monitor"),
                     dict(AGENT, ambient=True)]
        tasks(host, 500, *rows)
        result(host, 1000)
        note = ended(host, 1000 + seconds * 1000, seconds, 2 if case == "monitor" else 1)
        check("Sample checks" in note["text"] and "Sample helper" not in note["text"], "named commands")


def next_turn(program, _):
    with fake(program, "claude", background_wait_s=2) as host:
        host.send("turn", prompt="begin")
        tasks(host, 500, SHELL)
        result(host, 1000)
        ended(host, 3000, 2)
        host.send("turn", prompt="late")
        compare(len(host.args), 2, "new process for refused input")
        compare(host.frames[-1]["message"]["content"][0]["text"], "late", "refused input carried")
        # Nothing of the previous wait may end this turn.
        compare(host.send("tick", elapsed_ms=90000), [], "stale wait")
        result(host, 90001, "second")
        host.send("exit", code=0)
        compare([e["text"] for e in host.events if e.get("final")], ["ready", "second"], "both answers")


def follow_up(program, _):
    with fake(program, "claude", background_wait_s=2) as host:
        host.send("turn", prompt="begin")
        tasks(host, 500, SHELL)
        result(host, 1000)
        host.send("steer", prompt="question", elapsed_ms=2900)
        frame = host.frames[-1]
        compare(frame["priority"], "next", "accepted follow-up")
        quiet(host, 5000, "unread follow-up")
        host.send("in", elapsed_ms=5500, frame=dict(type="user", isReplay=True, uuid=frame["uuid"]))
        quiet(host, 9000, "unanswered follow-up")
        result(host, 10000, "answered")
        ended(host, 12000, 2, answer="answered")


def working(program, case):
    frames = dict(
        stream=dict(type="stream_event", event=dict(type="content_block_delta",
                    delta=dict(type="text_delta", text="."))),
        message=dict(type="assistant", message=dict(id="m", content=[dict(type="text", text="more")])),
        notice=dict(type="system", subtype="task_notification", task_id="other", status="completed"))
    with fake(program, "claude", background_wait_s=2) as host:
        host.send("turn", prompt="begin")
        tasks(host, 500, SHELL)
        result(host, 1000)
        host.send("in", elapsed_ms=2500, frame=frames[case])
        quiet(host, 4000, "ended while working")
        result(host, 5000)
        ended(host, 7000, 2)


def held(program, case):
    options = dict(background_wait_s=0 if case == "disabled" else 2, supervised=case == "supervised")
    with fake(program, "claude", keep=True, **options) as host:
        host.send("turn", prompt="begin")
        rows = [SHELL, AGENT] if case == "subagent" else [SHELL]
        tasks(host, 500, *rows)
        if case != "unanswered":
            result(host, 1000)
        if case == "interrupted":
            host.send("interrupt", elapsed_ms=2000)
        quiet(host, 100000, "wait not eligible")
        if case == "interrupted":
            result(host, 100001)
            host.send("exit", code=0)
            compare([e.get("status") for e in outcomes(host)], ["interrupted"], "stopped turn")
        else:
            if case == "unanswered":
                result(host, 100001)
            tasks(host, 100002)
            compare([e.get("status") for e in outcomes(host)], ["completed"], "work finished")
            compare(host.signals, [], "natural end")
        compare(waits(host), [], "unexpected wait end")


def targets(program, case):
    command, expected = dict(
        checks=("gh pr checks --watch --interval 30 41", dict(pr=41)),
        run=("cd /sample && gh run watch 73 --exit-status", dict(run=73)),
        chained=("gh pr checks 41 --watch && gh pr merge 41", None),
        ordinary=("sample-test --quiet", None))[case]
    with fake(program, "claude", background_wait_s=2) as host:
        host.send("turn", prompt="begin")
        block = dict(type="tool_use", id="call", name="Bash", input=dict(command=command, run_in_background=True))
        host.send("in", elapsed_ms=100, frame=dict(type="assistant", message=dict(id="m", content=[block])))
        host.send("in", elapsed_ms=200, frame=dict(type="system", subtype="task_started",
                                                   task_id="job", tool_use_id="call"))
        tasks(host, 500, SHELL)
        result(host, 1000)
        note = ended(host, 3000, 2)
        compare(note["background_wait"].get("ci_watch"), [expected] if expected else None, "watched target")
        check(command not in json.dumps(note), "command in wait report")
        check("_ci_watch" not in json.dumps(host.events), "private tool field")


def main(program):
    program = str(Path(program).resolve())
    cases = [("bounded/" + k, bounded, k) for k in ("default", "text", "number", "monitor", "kept")]
    cases += [("late", next_turn, None), ("follow", follow_up, None)]
    cases += [("working/" + k, working, k) for k in ("stream", "message", "notice")]
    cases += [("held/" + k, held, k) for k in
              ("subagent", "unanswered", "disabled", "supervised", "interrupted")]
    cases += [("target/" + k, targets, k) for k in ("checks", "run", "chained", "ordinary")]
    failures = 0
    for label, test, data in cases:
        try:
            test(program, data)
        except Exception as error:
            failures += 1
            print("FAIL claude/wait/" + label, str(error) if isinstance(error, Mismatch) else type(error).__name__)
        else:
            print("PASS claude/wait/" + label)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
