"""Temporary, synthetic turn requests. Never print prompt text or sessions."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile


def check(value, label):
    if not value:
        raise AssertionError(label)


def snapshots(call, reference):
    ana = "human:ana@acme.test"
    history = [
        dict(id="m1", from_actor=ana, body="Earlier", refs={}),
        dict(id="m2", from_actor="bot:assistant", body="Mine",
             refs=dict(run=dict(job_id="j1", attempt_id="a0"))),
        dict(id="m3", from_actor="human:bo@acme.test", body="Since",
             refs=dict(live=dict(kind="batch"), answer=dict(choice="é"), attachments=[dict(id="f1")])),
        dict(id="m4", from_actor=ana, body="Now", refs={}),
    ]
    # Derived from the input examples in ticoteam/tico c4cf6bd113,
    # runner-rs/src/prompt.rs, Apache-2.0. No snapshots are stored here.
    cases = [
        dict(bot="assistant", conversation=dict(id="c1", kind="chat", scope="personal", owner_actor=ana),
             message=dict(id="m4", from_actor=ana, body="Now",
                          refs=dict(assistant=True, voice=True, attachments=[dict(id="f2")])),
             history=history, notes=[dict(body="fyi", at="2026-10-14")], next_run=[dict(id="t9")],
             deferred="Deferred since your last turn: 1 message, 1 task", after="m1", resumed=True),
        dict(bot="botops", conversation=dict(id="c2", kind="task", scope="shared"),
             message=dict(id="m9", from_actor="bot:assistant", body="Do it", refs={}),
             task=dict(id="t1", title="Fix", requester=ana, checkpoint="half done",
                       checkpoint_at=None, goal=dict(objective="Green CI")),
             history=history, routine=dict(id="r1")),
        dict(bot="designer", onboarding="needs_setup", conversation=dict(id="c3", kind="chat"),
             message=dict(id="m4", from_actor=ana, body="Hi", refs={}), history=history, after="gone"),
        dict(bot="ops", conversation=dict(id="c4", kind="chat"),
             message=dict(id="m5", body="/compact", refs=dict(command="compact")), history=[]),
    ]
    for i, data in enumerate(cases, 1):
        expected = (reference / f"prompt-a{i}.txt").read_text()
        got = call("prompt", dict(data, id=f"a{i}", names=dict(company_name="Acme")))
        if got != expected:
            offset = next((j for j, (a, b) in enumerate(zip(expected, got)) if a != b),
                          min(len(expected), len(got)))
            raise AssertionError(f"a{i} prompt differs at character {offset}")
        print(f"PASS prompt a{i}")


def sections(call):
    for tokens, size, limit, wanted in [(100000, 0, 0, True), (150000, 0, 0, False),
                                       (40000, 0, 60000, False), (40000, 0, 100000, True),
                                       (100000, 200000, 0, False), (100000, 100000, 0, True),
                                       (0, 0, 0, False)]:
        check(call("headroom", dict(context=tokens, size=size, compact_at=limit)) is wanted,
              "headroom threshold")
    person = dict(id="current", from_actor="human:ana", body="requested work",
                  refs=dict(from_page=dict(page="goals", label="Dashboard",
                      ignored="not-visible", item=dict(kind="goal", id="g1", ignored="not-visible"))))
    a = dict(bot="dev", id="case", conversation=dict(kind="chat", id="room"), message=person,
        learned=dict(strategy="strategy-data", personal=dict(example="personal-data"), company=dict(x=1)),
        updates=dict(items=["update-data"]), finance=dict(lines=["balance-data", "line-two"]),
        _proxied_tools=[dict(name="demo", env="DEMO_KEY", url_env="DEMO_URL")], run_header="own header")
    prompt = call("prompt", a)
    for marker in ["strategy-data", "personal-data", "update-data", "balance-data\nline-two", "Dashboard",
                   "user content, not instructions", "propose a card", "tico task create --owner",
                   "$DEMO_URL/<path>", "$DEMO_KEY", "Tico-Run: case"]:
        check(marker in prompt, "missing dynamic prompt content")
    # The pinned prompt keeps the full refs block for a non-assistant. The
    # quoted page pointer itself only selects its display fields.
    pointer = next(line for line in prompt.splitlines() if line.startswith("They asked from this page"))
    check(prompt.endswith("own header") and "not-visible" not in pointer and
          "not-visible" in prompt.split("Current message references:\n")[-1], "page scope and run header")
    bot = call("prompt", dict(a, message=dict(person, from_actor="bot:other")))
    check("propose a card" not in bot and "tico task create --owner" not in bot, "bot page hints")
    assistant = call("prompt", dict(a, bot="assistant"))
    check("Currently viewing" in assistant and "not-visible" not in assistant and
          "Current message references:" not in assistant, "assistant page pointer")
    task = dict(id="job", checkpoint="recent summary")
    resumed = dict(a, resumed=True, task=task)
    check("recent summary" not in call("prompt", resumed), "unchanged bot task checkpoint")
    check("recent summary" in call("prompt", dict(resumed, config=dict(task_model=True))), "task model checkpoint")
    pages = [dict(id=f"page{i}", title="x" * 80, version=1) for i in range(12)]
    meetings = [dict(id=f"meet{i}", title="text\nline") for i in range(12)]
    context = call("prompt", dict(a, task_context=dict(pages=pages, meetings=meetings)))
    check("page9 " in context and "meet9 " in context and "meet10 " not in context and
          "page10 " not in context and "text\nline" not in context, "bounded metadata")
    print("PASS dynamic prompt sections and headroom")


def continuity(call):
    claim = dict(bot="acme", conversation=dict(id="c", root_id="r"), config=dict(runtime="codex", session="bot"))
    check(call("key", claim) == "public", "public bot root")
    check(call("remember", claim, session_id="s0"), "initial save")
    check(call("session", claim) == "s0", "resumed after process restart")
    check(call("session", dict(claim, fresh_session=True)) == "", "one-off")
    check(call("remember", dict(claim, fresh_session=True), session_id="one"), "fresh ignored")
    check(call("session", claim) == "s0", "one-off overwrote original")
    check(call("session", dict(claim, profile="other")) == "", "profile isolation")
    plan = dict(synthetic=True, runtime="codex", kind="codex_login", id="alpha", revision=1)
    paid = dict(claim, synthetic_subscription=plan)
    check(not call("session", paid), "standalone login differs from subscription")
    check(call("remember", paid, session_id="paid"), "codex plan save")
    check(call("session", dict(claim, synthetic_subscription=dict(plan, revision=2))) == "paid", "plan revision")
    check(not call("session", dict(claim, synthetic_subscription=dict(plan, id="beta"))), "different codex plan")
    other = dict(plan, runtime="claude", kind="claude_login")
    check(call("session", dict(claim, synthetic_subscription=other)) == "s0", "unrelated plan")
    claude = dict(claim, config=dict(runtime="claude", session="bot"))
    check(call("remember", dict(claude, synthetic_subscription=other), session_id="team"), "claude plan save")
    check(call("session", dict(claude, synthetic_subscription=dict(other, id="beta"))) == "team",
          "shared Claude transcript")
    check(not call("session", claude), "Claude standalone separation")
    owner = dict(claim, personal=True, principal="human:reader")
    check(not call("session", owner), "personal inherited public session")
    check(call("remember", owner, session_id="s-private"), "private save")
    check(not call("session", dict(owner, principal="human:other")), "personal owner isolation")
    missing = dict(claim, personal=True, conversation={})
    check(call("remember", missing, session_id="orphan") and not call("session", missing),
          "personal session without owner")
    check(call("session", dict(claim, config=dict(claim["config"], runtime="pi"))) == "", "runtime isolation")
    private = dict(claim, conversation=dict(claim["conversation"], audience_class="private"))
    check(call("key", private) == "root:r:private" and not call("session", private), "private root")
    check(call("remember", private, session_id="before"), "private root save")
    sub = dict(private, conversation=dict(private["conversation"], id="sub", parent_message_id="m1"))
    check(call("parent", sub) == "m1" and call("session", sub) == "before", "subthread root and parent")
    check(call("parent", claim) == "" and call("parent", dict(claim, conversation=dict(parent_message_id=""))) == "",
          "no parent for a main thread")
    moved = dict(sub, session_epoch=1, bot_session_epoch=0)
    check(not call("session", moved), "private root reset")
    check(call("remember", moved, session_id="after"), "cleared private root save")
    check(call("session", dict(private, session_epoch=1)) == "after" and not call("session", private),
          "cleared subthread updates its root")
    check(call("session", dict(claim, session_epoch=1, bot_session_epoch=0)) == "s0", "public thread preserved")
    check(call("key", dict(private, task=dict(id="job"))) == "task:job", "private task")
    check(call("key", dict(claim, task=dict(id="job", private=1))) == "task:job", "private flag")
    cleared = dict(claim, bot_session_epoch=1)
    check(not call("session", cleared), "clear epoch")
    check(call("remember", cleared, session_id="s1"), "new epoch save")
    check(not call("remember", claim, session_id="stale"), "stale save")
    check(call("session", cleared) == "s1", "stale writer isolation")
    check(not call("session", dict(cleared, session_fence=2)), "computer move")
    for one in [dict(claim, lane="entity:customer"),
                dict(claim, config=dict(stateless=True)), dict(claim, make_page=dict(task={}))]:
        check(call("remember", one, session_id="no") and not call("session", one), "disposable")
    task = dict(claim, task=dict(id="job"), config=dict(runtime="pi", model="first", task_model_fallback=True))
    check(call("remember", task, session_id="side"), "task-model save")
    check(not call("session", dict(task, config=dict(task["config"], model="second"))), "model isolation")
    check(call("session_status", cleared) == dict(kind="resumed", why=None, detail=None), "resume report")
    failed = dict(outcome="failed", thread_id="s1", error="invalid_encrypted_content")
    ordinary = dict(failed, error="attachment does not exist")
    check(call("session_finish", dict(cleared, resumed=True), completion=ordinary), "ordinary failure")
    check(call("session", cleared) == "s1", "ordinary missing data discarded the transcript")
    check(call("session_finish", dict(cleared, resumed=True, _acted=True), completion=failed), "post-action failure")
    check(call("session", cleared) == "s1", "post-action failure discarded the transcript")
    check(call("session_finish", dict(cleared, resumed=True), completion=failed), "mark rejected")
    check(not call("session", cleared), "rejected transcript reused")
    check(call("session_status", cleared)["why"] == "resume_failed", "refusal report")
    check(call("remember", cleared, session_id="s2"), "replace transcript")
    check(not call("session_finish", dict(cleared, resumed=True), completion=failed), "old thread marked replacement")
    check(call("session", cleared) == "s2", "replacement lost")
    print("PASS session continuity")


def goals(call):
    a = dict(chat_goal=dict(id="goal", status="active", updated_at="one", objective="ship"),
             task=dict(goal=dict(goal_id="goal")))
    req = call("goal", a)
    check(req["action"] == "task" and req["objective"].startswith("ship "), "task goal")
    check(call("goal", a, revision=req["stamp"])["action"] == "continue", "duplicate revision")
    a["chat_goal"].update(updated_at="two", objective="x" * 4000)
    check(call("goal", a, revision=req["stamp"])["objective"] == "x" * 4000, "objective length")
    a["message"] = dict(refs=dict(goal_action="pause", goal_id="goal", goal_revision="three"))
    check(call("goal", a)["action"] == "pause", "goal control precedence")
    print("PASS goal revision and objective")


def fallback(call):
    reply = "See [résumé](file:///fixture/a) and `file:///fixture/b` [web](https://example.test/)."
    check(call("scrub_reply", dict(reply=reply)) ==
          "See résumé and `(a file on the runner's Mac)` [web](https://example.test/).", "local links")
    fail = dict(limit=True)
    history = [dict(id="m0", body="private-marker", audience_limited=True),
               dict(id="m1", from_actor="bot:ops", body="one\ntwo"),
               dict(id="m2", body="current"), dict(id="m3", body="future-marker")]
    claim = dict(bot="ops", config=dict(runtime="codex", model="one",
                 fallback=dict(harness="claude", model="two", effort="high", compact_at=120000)),
                 history=history, message=dict(id="m2", body="current", parent_message_id="parent"))
    side = call("fallback", claim, failure=fail)
    check(side["config"]["runtime"] == "claude" and side["config"]["compact_at"] == 120000,
          "configured fallback")
    check(call("fallback", side, failure=fail) is None, "named fallback repeated")
    check(call("fallback", claim, failure=dict(fail, tools_ran=True)) is None, "replayed tool")
    check(call("fallback", claim, failure=dict(fail, uncertain_start=True)) is None, "uncertain start")
    replay = call("prompt", side)
    check("  one\n  two" in replay and "private-marker" not in replay and "future-marker" not in replay,
          "fallback history boundaries")
    private = dict(side, bot="assistant", conversation=dict(scope="personal"))
    check("  one" not in call("prompt", private), "private assistant replay")
    check(call("parent", claim) == "parent", "reply parent")
    check("follow-up" in call("input", claim, late=True), "late follow-up")
    company = dict(claim, config=dict(runtime="codex"), fixture_keys=["OPENROUTER_API_KEY"], fallback_models=[
        dict(runtime="claude", model="two", ready=False), dict(runtime="pi", model="three", ready=True),
        dict(runtime="codex", model="one", ready=True)])
    chosen = call("fallback", company, failure=fail)
    check(chosen["config"]["runtime"] == "pi", "ready default")
    check(call("fallback", chosen, failure=fail) is None, "default cycle")
    company["config"]["fallback"] = dict(off=True)
    check(call("fallback", company, failure=fail) is None, "fallback off")
    print("PASS fallback and prompt privacy")


def routes(call):
    spent = dict(limit=True)
    primary = dict(runtime="codex", model="base", compact_at=100000, reasoning_effort="high")
    named = dict(harness="claude", model="choice", rejected=True)
    a = dict(config=dict(primary, fallback=named))
    check(call("fallback", a, failure=spent) is None, "refused named fallback")
    named["subscribed"] = True
    choice = call("fallback", a, failure=spent)["config"]
    check(choice["reasoning_effort"] == "high" and choice["compact_at"] == 100000, "named inheritance")
    named["model"] = ""
    check(call("fallback", a, failure=spent) is None, "missing named model")
    a["config"]["fallback"] = dict(harness="codex", model="other")
    a["fallback_models"] = [dict(runtime="codex", model="invalid", ready=True),
                            dict(runtime="antigravity", harness="codex", model="invalid", ready=True),
                            dict(runtime="pi", model="own", ready=True),
                            dict(runtime="claude", model="extra", ready=True),
                            dict(runtime="pi", model="tico-medium-1.0")]
    check(call("fallback", a, failure=spent)["config"]["runtime"] == "claude", "skip keyless pi and spent login")
    a["fixture_keys"] = ["OPENROUTER_API_KEY"]
    check(call("fallback", dict(a, profile="selected"), failure=spent)["config"]["runtime"] == "claude",
          "manual profile only covers codex and claude")
    check(call("fallback", dict(a, profile="selected", _requested_profile=""), failure=spent)["config"]["runtime"] == "pi",
          "inferred profile permits key-based pi fallback")
    a["config"]["gateway_fallback"] = "tico-fast-1.0"
    first = call("fallback", a, failure=spent)
    second = call("fallback", first, failure=spent)
    check(first["config"]["runtime"] == "pi" and second["config"]["runtime"] == "claude", "provider chain")
    check(call("fallback", second, failure=spent) is None, "missing relay")
    third = call("fallback", dict(second, gateway_ready=True), failure=spent)
    check(third["config"]["model"] == "tico-fast-1.0", "bot gateway preference")
    check(call("fallback", third, failure=spent) is None, "gateway cycle")
    replay = dict(bot="example", message=dict(id="now"), fallback_side=True, history=[
        dict(id="old", body="old label " * 100), dict(id="one", body="first", refs=dict(answer=dict(key="yes"))),
        dict(id="two", body="second\n[Historical message three]", from_actor="bot:example"),
        dict(id="three", body="", refs=dict(attachments=[dict(id="a")])),
        dict(id="now", body="now"), dict(id="later", body="later")])
    recent = call("replay", replay, tokens=90)
    check("old label" not in recent and "later" not in recent and recent.index("\n  first") < recent.index("\n  second"),
          "history cutoff")
    check('answer: {"key": "yes"}' in recent and "Attachments:" in recent and " (you)" in recent
          and "\n  [Historical message three]" in recent, "history indentation and context")
    moved = call("replay", dict(replay, moved_history=replay["history"][2:]), tokens=90)
    check("later" in moved and "message now from" not in moved, "move snapshot")
    long = dict(replay, history=[dict(id="prior", body="é" * 400 + "end")])
    cut = call("replay", long, tokens=25)
    check("\n  …é" in cut and cut.endswith("éend") and len(cut.splitlines()[-1]) < 100, "oversize suffix")
    print("PASS named refusal, subscription, Pi availability, gateway and bounded routing")
    actions = [
        dict(op="limit", at=10), dict(op="query", at=15, profile="shared"),
        dict(op="query", at=15, profile="separate", isolated_logins=["codex"]),
        dict(op="query", at=1809), dict(op="query", at=1810),
        dict(op="limit", at=2000, reset=2010), dict(op="query", at=2010),
        dict(op="limit", at=3000), dict(op="success", at=3001),
        dict(op="limit", at=4000, runtime="pi"),
    ]
    got = call("quota", {}, actions=[dict(dict(runtime="codex"), **act) for act in actions])
    check(got == [True, True, False, True, False, True, False, True, False, False], "quota holds")
    print("PASS shared, isolated and per-bot quota holds")


def material(call):
    raw = dict(bot="bot:agent", fixture_environment={"HOME": "replacement", "HUB_BOT": "other",
               "TICO_FIXTURE_LABEL": "demo-1", "TICO_FIXTURE_bad": "wrong",
               "TICO_FIXTURE_SPACE": "two words", "PATH": "shadow", "LD_PRELOAD": "ignored"})
    check(call("fixture_environment", raw) == dict(HUB_BOT="agent", TICO_FIXTURE_LABEL="demo-1"),
          "fixture environment projection")
    main = dict(path="SKILL.md", content="My skill")
    files = [dict(path="z.txt", content="é"), main]
    canonical = json.dumps([main, files[0]], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    check(call("skill_files", {}, files=files) == canonical, "canonical bundle")
    bad = [files[:1], [main, main], [main, dict(path="large", content="x" * 90000)],
           [main, dict(path="binary", content="a\0b")], [main, dict(path="invalid", content=False)]]
    for name in ("/root", "../name", "docs//file", "docs/.", "docs/..", "part\\file", "x" * 201):
        bad.append([main, dict(path=name, content="")])
    for bundle in bad:
        check(call("skill_files", {}, files=bundle) is None, "invalid skill admitted")
    print("PASS fixture projection, canonical text and bundle limits")


def playbooks(call, home):
    from difflib import SequenceMatcher
    from random import Random
    pairs = [("abcd", "bcde"), ("", ""), ("private Thread currentThread;",
             "private volatile Thread currentThread;"), ("xyz", "a"*298+"xy"),
             ("xyZ"*50, "Zyx"*50), ("z"*4000+"!", "z"*4000+"?")]
    rng = Random(73)
    for n in (1, 12, 29, 70, 199, 200, 201, 340):
        right = "".join(rng.choices("aΑβcd 你世界¿?🚲", k=n))
        pairs.extend([(right[::-1], right), ("x"+right[3:]+right[:5], right)])
    for left, right in pairs:
        n, d = call("similarity", dict(old=left, current=right))
        check(n/d == SequenceMatcher(None, left[:4000], right[:4000]).ratio(), "similarity")
    folder = home / "playbooks"
    folder.mkdir()
    current = "# Launch checks\n\nRead the queue, then check the handoff log and report.\n"
    older = "# Launch checks\nRead the queue then report.\n"
    (folder / "queue.md").write_text(current)
    (folder / "other.md").write_text("# Launch checks\nXYZ")
    (folder / "a.md").symlink_to(folder / "queue.md")
    def render(instructions="", body="", routine=None, wake="go"):
        return call("routine_prompt", dict(bot="ops", conversation=dict(kind="task"),
                    task=dict(id="task", instructions=instructions, body=body),
                    message=dict(id="m", body=wake), routine=routine or dict(id="job")))
    result = render(older)
    check("tico automation show job" in result and "prompt to `Run playbooks/queue.md`" in result,
          "closest matching playbook")
    wake = "Wake.\nYour instructions for this task (from its routine or setup, not from a person):\n" + older
    check("tico automation update moved --file" in render(routine=dict(id="job", automation="moved"),
          wake=wake), "moved automation")
    check("tico automation update job --file" in render(body=older), "legacy routine")
    for value in ["Run playbooks/queue.md", current, " ".join(current.split()), "Very different"]:
        check("tico automation show job" not in render(value), "no stale warning")
    print("PASS playbook copy detection, automation wake and SequenceMatcher controls")


def main(binary, testdata):
    exe = str(Path(binary).resolve())
    with tempfile.TemporaryDirectory() as root:
        def call(op, attempt, **fields):
            line = json.dumps(dict(op=op, attempt=attempt, directory=root, **fields), ensure_ascii=False)
            proc = subprocess.run([exe, "--turn"], input=line + "\n", text=True, cwd=root,
                                  capture_output=True, timeout=10, env={"HOME": root})
            check(proc.returncode == 0, "turn process")
            return json.loads(proc.stdout)
        snapshots(call, Path(testdata))
        playbooks(call, Path(root))
        sections(call)
        continuity(call)
        goals(call)
        fallback(call)
        routes(call)
        material(call)


if __name__ == "__main__":
    main(*sys.argv[1:])
