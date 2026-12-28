"""Drive the runner. Only the operations and model projections live here."""
import json
import subprocess
import sys
from pathlib import Path


binary, directory = map(Path, sys.argv[1:])
assert __debug__, "these tests require assertions"
update = dict(release="0.3.46", desired="0.3.47", runner_drain=True)


def op(name, aid="", **args):
    return {"op": name, "aid": aid, **args}


def run(events, *, refused=(), **config):
    req = json.dumps(dict(events=events, **config)) + "\n"
    reply = subprocess.run(
        [binary.resolve(), "--lifecycle"], input=req, text=True, capture_output=True,
        check=True, timeout=20,
    )
    states = json.loads(reply.stdout)["states"]
    assert len(states) == len(events)
    for i, (event, state) in enumerate(zip(events, states)):
        assert state["ok"] == (i not in refused), (i, event, state)
    return states


def save(model, case, rows):
    path = directory / f"{model}-{case}.jsonl"
    with path.open("w", encoding="utf8") as stream:
        for action, state in rows:
            line = dict(state=state)
            if action:
                line["action"] = action
            stream.write(json.dumps(line) + "\n")
    print(f"Recorded {path.stem} with {len(rows)} observations", flush=True)


def drain_cases():
    actions = {
        "observe": None, "check": "IdleCheck", "poll_begin": "DecideStart",
        "poll_end": "DecideEnd", "defer_begin": "DrainStart", "defer_end": "DrainEnd",
    }
    variables = ("pending", "running", "state", "decides", "dpc", "bpc", "launches",
                 "updaterAlive", "claimedWhileUpdating")
    poll = [op("poll_begin"), op("poll_end")]
    check = op("check")
    cases = {
        "normal": [check, *poll, check, check, *poll, check],
        "decide-race": [*poll, poll[0], check, poll[1], check, *poll, check],
        "drain": [*poll, op("defer_begin", at_ms=1_801_000), op("defer_end"), check],
    }
    for name, schedule in cases.items():
        events = [op("observe"), *schedule]
        config = dict(update, kind="checkout" if name == "drain" else "docker", drain_timeout_seconds=300)
        states = run(events, **config)
        rows = [(actions[e["op"]], {k: s[k] for k in variables}) for e, s in zip(events, states)]
        assert all(not s["claimedWhileUpdating"] for s in states)
        assert states[-1]["launches"] == int(name != "drain")
        assert states[-1]["blocked"] == (name != "drain")
        if name == "decide-race":
            assert states[5]["running"] and not states[5]["pending"]
        if name == "normal":
            assert not states[1]["blocked"] and states[3]["state"] == "waiting"
        save("RunnerUpdateDrain", name, rows)


def release_case(name, actions):
    def first(action, **kw):
        return op(action, "a1", **kw)

    start = [first("claim", thread="lane"), first("start")]
    if name not in ("turn-running", "interrupt-ends", "interrupt-timeout"):
        start.append(first("turn_end"))
    event_map = {
        "Lose": [first("renew", status=409)],
        "LoseKept": [first("renew", status=409)],
        "Interrupt1": [first("interrupt")],
        "Park1": [first("release")],
        "ReleaseIf": [first("settle")],
        "Refuse1": [first("release")],
        "GiveUp1": [first("release", at_ms=15_000)],
        "Stop1": [first("stop_host")],
        "Take2": [op("claim", "a2", thread="lane"), op("start", "a2")],
        "Park2": [op("turn_end", "a2"), op("release", "a2"), op("settle", "a2")],
    }
    event_map["Fresh2"] = event_map["Take2"]
    events = start.copy()
    samples = [(None, len(events) - 1)]
    for action in actions:
        if action == "Interrupt1":
            events.extend(event_map[action])
            samples.append((action, len(events) - 1))
            events.append(first("release"))
            if name == "interrupt-ends":
                events.append(first("turn_end", at_ms=500))
            continue
        events.extend(event_map[action])
        samples.append((action, len(events) - 1))
    states = run(events, capacity=2)
    rows = []
    latest = {}
    by = "none"
    cursor = 0
    for action, index in samples:
        while cursor <= index:
            state = states[cursor]
            latest[state["aid"]] = state
            cursor += 1
        one, two = latest["a1"], latest.get("a2")
        held = state["parked"]
        assert len(held) <= 1
        parked = "s" + str(held[0]["handle"]) if held else "none"
        owner = held[0]["owner"] if held else "none"
        second = "idle" if not two else ("released" if two["phase"] == "done" else "s" + str(two["handle"]))
        killed = ["s" + str(n) for n in state["killed"]]
        observation = dict(pc1=one["phase"], turn1=one["turn"], lost=one["lost"],
                           parked=parked, parkedBy=owner, a2=second, killed=killed,
                           foreignEvicted=by == "a2" and owner != "a2")
        assert not observation["foreignEvicted"] and parked not in killed and second not in killed
        if action == "Interrupt1":
            waiting = states[index + 1]
            assert waiting["phase"] == "running" and waiting["interrupt_deadline_ms"] == 15_000
        if action == "Take2":
            assert second == "s1"
        if action == "Fresh2":
            assert second == "s2"
        by = owner
        rows.append((action, observation))
    assert by == "a2"
    save("CodexReleaseHost", name, rows)


def release_cases():
    release_case("handoff", ["Park1", "ReleaseIf", "Take2", "Park2"])
    release_case("lost-before-release", ["Lose", "Park1", "Stop1", "Fresh2", "Park2"])
    release_case("lost-after-park", ["Park1", "LoseKept", "Take2", "Park2", "ReleaseIf"])
    release_case("lost-kept", ["Park1", "LoseKept", "ReleaseIf", "Fresh2", "Park2"])
    release_case("turn-running", ["Refuse1", "Stop1", "Fresh2", "Park2"])
    release_case("interrupt-ends", ["Interrupt1", "Park1", "ReleaseIf", "Take2", "Park2"])
    release_case("interrupt-timeout", ["Interrupt1", "GiveUp1", "Stop1", "Fresh2", "Park2"])


def updates():
    pending = run([op("heartbeat", restart=True, main_busy=True), op("check"),
                   op("heartbeat", restart=True, main_busy=False), op("check")], runner_drain=True)
    assert not pending[1]["restart_ready"] and pending[-1]["restart_ready"]
    for modern in [False, True]:
        old = run([op("check", processes=1), op("heartbeat", restart=True, at_ms=1000),
                   op("check", processes=1, at_ms=1_200_999),
                   op("check", processes=1, at_ms=1_201_000), op("check")],
                  runner_drain=modern, capacity=3)
        assert [s["blocked"] for s in old[:4]] == [False, modern, modern, True], old
        assert old[2]["draining"] == modern and old[-1]["restart_ready"]
    for have, want, behind in [
        ("dev", "1.2.3", True), ("1.2.3", "v1.2.3", False), ("2.0.0", "1.9.9", False),
        ("1.2.3-alpha.9", "1.2.3-alpha.10", True), ("1.0.0-rc.1", "1.0.0", True),
        ("1.0.0", "1.1.0-", False), ("1.0.0", "", False), ("0.1", "0.2", False),
    ]:
        assert run([op("heartbeat")], release=have, desired=want)[0]["pending"] == behind
    # Legacy claim window, active jobs, an unanswered claim, and a single idle launch.
    states = run([
        op("heartbeat"), op("check", processes=1), op("check", processes=1, at_ms=1_200_000),
        op("check", pending_claim=True), op("check"), op("check"),
    ], **dict(update, runner_drain=False, capacity=3))
    assert [x["blocked"] for x in states[1:]] == [False, True, True, True, True]
    assert states[3]["posts"] == 0 and states[-1]["posts"] == 1
    # Deferring an old release cannot erase a newer pending target.
    states = run([
        op("heartbeat"), op("defer_begin", at_ms=1_000), op("heartbeat", desired="0.3.48"),
        op("defer_end"), op("check"),
    ], drain_timeout_seconds=1, **update)
    assert states[-2]["target"] == "0.3.48" and states[-1]["launches"] == 1
    # Unknown Docker outcomes hold across reload and mismatched replies.
    hold = run([op("heartbeat")], endpoint={"state": "uncertain", "to": "x"}, kind="docker", **update)[0]
    assert hold["hold"] == "x"
    states = run([
        op("heartbeat"), op("endpoint", state="healthy", to="y"), op("heartbeat"),
        op("endpoint", state="failed", to="x"), op("heartbeat"),
    ], kind="docker", hold=hold["hold"], endpoint={"state": "unreachable"})
    assert states[0]["blocked"] and states[2]["blocked"] and not states[-1]["blocked"]
    no_sidecar = run([op("heartbeat")], kind="docker", endpoint={"state": "unreachable"}, **update)
    assert not no_sidecar[0]["blocked"]
    conflict = run([op("heartbeat"), op("check")], kind="docker", endpoint={"start_code": 409}, **update)
    assert conflict[1]["running"] and conflict[1]["posts"] == 1 and conflict[1]["launches"] == 0
    waits = run([
        op("heartbeat"), op("check"), op("heartbeat", at_ms=119_999), op("heartbeat", at_ms=120_000),
        op("check"), op("heartbeat", at_ms=420_000), op("check"), op("heartbeat", desired="0.3.48"),
    ], **update, endpoint={"start_code": 500})
    assert not waits[2]["pending"] and waits[3]["pending"]
    assert waits[6]["state"] == "blocked" and waits[6]["retry_ms"] == 1_320_000
    assert waits[7]["pending"]
    held = run([
        op("heartbeat", job_hold=True), op("check", job_hold=True),
        op("check", job_hold=False), op("check"),
    ], **update)
    assert not held[1]["blocked"] and held[1]["draining"] and held[1]["posts"] == 0
    assert held[2]["blocked"] and held[3]["posts"] == 1
    shutdown = run([op("heartbeat"), op("shutdown"), op("check")], **update)
    assert shutdown[-1]["blocked"] and not shutdown[-1]["posts"]
    failed = dict(state="failed", target=update["desired"])
    waits = run([op("heartbeat"), op("heartbeat", at_ms=21_600_000)], **update, endpoint=failed)
    assert waits[0]["state"] == "failed" and waits[1]["pending"]
    stalled = run([op("heartbeat", at_ms=899_999), op("heartbeat", at_ms=900_000),
                   op("heartbeat", at_ms=22_500_000)], **update,
                  endpoint=dict(failed, state="updating", alive=False))
    assert stalled[0]["running"] and stalled[1]["state"] == "failed" and stalled[2]["pending"]
    dirty = dict(failed, state="blocked")
    retry = run([op("heartbeat"), op("check", processes=1), op("heartbeat", at_ms=600_000),
                 op("check"), op("heartbeat")], **update, endpoint=dirty)
    assert retry[2]["state"] == "blocked" and retry[-1]["pending"]
    low = dict(failed, error="no space left", free_now=10)
    disk = run([op("heartbeat"), op("endpoint", **dict(low, free_now=11)), op("heartbeat")],
               kind="docker", **update, endpoint=low)
    assert disk[0]["state"] == "failed" and disk[2]["pending"]
    for fixture in [dict(dirty, before_start=True), dict(dirty, checkout_clean=True),
                    dict(failed, error="could not start the update: fixture", launcher_repaired=True),
                    dict(failed, lock="index.lock", lock_cleared=True)]:
        assert run([op("heartbeat")], endpoint=fixture, **update)[0]["pending"]
    print("Lifecycle version, updates, claims, deferrals and hold recovery passed")


def reports():
    want = update["desired"]

    def said(endpoint, **config):
        state = run([op("heartbeat")], **{**update, **config}, endpoint=endpoint)[0]
        return state["state"], state["update_error"]

    # A saved branch refusal follows the current recovery marks. It neither
    # starts an update nor turns missing evidence into a safe answer.
    saved = "the checkout is on branch demo/fix; switch it to main to follow releases"
    refused = dict(state="blocked", target=want, error=saved)
    clean = dict(branch="demo/fix", changed=[], operation="")
    marks = [clean, dict(clean, changed=["app.py", "b.py"]), dict(clean, operation="merge"),
             dict(clean, changed=["app.py"], operation="unknown"), dict(branch="demo/fix"),
             dict(clean, changed=None), {}, clean]
    events = []
    for mark in marks:
        events += [op("endpoint", **refused, recovery=mark), op("heartbeat"), op("check", processes=1)]
    states = run(events, **update, capacity=3)
    notes = [state["update_error"] for state in states[1::3]]
    assert all(s["state"] == "blocked" and not s["posts"] and not s["blocked"] for s in states[1::3])
    assert "demo/fix" in notes[0] and "automatically" in notes[0] and notes[-1] == notes[0]
    assert "cannot recover" in notes[1] and "app.py, b.py" in notes[1]
    assert "cannot recover" in notes[2] and "merge in progress" in notes[2]
    assert "cannot recover" in notes[3] and "operation in progress" in notes[3]
    assert notes[4:7] == [saved] * 3
    # Only a branch refusal is replaced.
    other = dict(refused, error="cannot inspect the checkout commit", recovery=clean)
    assert said(other) == ("blocked", "cannot inspect the checkout commit")
    changed = dict(refused, error="the checkout has 1 changed file: no space left.txt")
    assert said(changed) == ("blocked", changed["error"])
    links = dict(flattened=["AGENTS.md"])
    note = said(dict(changed, links=links))[1]
    assert note.startswith(changed["error"]) and note.endswith("flattened links: AGENTS.md")
    note = said(dict(changed, links=dict(links, only_flattened=True)))[1]
    assert note.startswith("only flattened") and "changed file" not in note

    assert said({}, pinned=True) == ("pinned", f"pinned to this release; the server runs {want}")
    assert said({}, unavailable=True)[1].startswith("no supervisor")
    assert said({}, unavailable=True, kind="docker")[1].startswith("no updater")
    assert said({}, desired=update["release"]) == ("idle", "")
    away = dict(state="unreachable")
    assert said(away, kind="docker") == ("failed", "the updater did not answer")
    wrong = said(dict(state="healthy", to=want), kind="docker")
    assert wrong == ("failed", f"updated to {want}, but this runner still reports {update['release']}")
    full = said(dict(state="failed", target=want, error="ENOSPC: write"))
    assert full[0] == "failed" and full[1].startswith("Not enough disk space")
    assert said(dict(state="rolled_back", target=want, error="x" * 400)) == ("rolled_back", "x" * 300)

    states = run([op("heartbeat"), op("check"), op("heartbeat", at_ms=120_000), op("check"),
                  op("heartbeat", at_ms=420_000), op("check")], **update, endpoint=dict(start_code=500))
    why = "the updater answered 500; retrying in"
    assert [states[i]["update_error"] for i in (0, 1, 2, 3, 5)] == [
        "", f"update paused: {why} 2 minutes", "", f"update paused: {why} 5 minutes",
        f"update blocked after 3 tries: {why} 15 minutes"]
    waiting = run([op("heartbeat"), op("check", processes=1, at_ms=1_000)], **update, drain_timeout_seconds=1)
    assert waiting[1]["update_error"] == "update paused: this computer still has work running; retrying in 2 minutes"
    failed = run([op("heartbeat"), op("check")], kind="docker", **update, endpoint=dict(start_code=503))
    assert failed[1]["update_error"] == "could not start the update: the updater answered 503"

    # A held container change names its target and the missing outcome.
    states = run([
        op("heartbeat"), op("endpoint", **away), op("heartbeat"),
        op("endpoint", state="healthy", to="y"), op("heartbeat"),
        op("endpoint", state="uncertain", to="x", message="still stopping", unsaved=True), op("heartbeat"),
        op("endpoint", state="failed", to="x"), op("heartbeat"),
    ], kind="docker", endpoint=dict(state="restarting", to="x", message="replacing"))
    notes = [state["update_error"] for state in states[::2]]
    assert notes[0] == "replacing" and "for x and did not answer" in notes[1]
    assert "it says healthy" in notes[2] and notes[4] == ""
    assert notes[3].startswith("still stopping") and "a restart would lose it" in notes[3]
    assert all(state["blocked"] for state in states[:-1]) and not states[-1]["blocked"]
    print("Lifecycle update reports, branch recovery notes and hold explanations passed")


def attempts():
    decimal = run([op("claim", "fraction", lease_seconds=45.125),
                   op("renew", "fraction", sent_ms=750, at_ms=1_000, lease_seconds=60.5),
                   op("renew", "fraction", status=409, retryable=True)])
    assert decimal[0]["deadline_ms"] == 30_125 and decimal[1]["deadline_ms"] == 51_250
    assert not decimal[2]["lost"]
    states = run([
        op("claim", "a"), op("start", "a"), op("tick", "a", at_ms=10_000),
        op("renew", "a", sent_ms=10_000, at_ms=12_000, lease_seconds=70),
        op("renew", "a", at_ms=22_000, status=503), op("renew", "a", status=409),
        op("tick", "a", at_ms=31_999), op("tick", "a", at_ms=32_000),
        op("recover", attempts=["a", "b"]), op("exit", "a"), op("recover", attempts=["a", "b"]),
    ])
    assert states[0]["deadline_ms"] == 45_000 and states[2]["renew_due"] == ["a"]
    assert states[3]["deadline_ms"] == states[4]["deadline_ms"] == 70_000
    assert not states[4]["lost"] and states[5]["lost"]
    assert states[6]["salvaging"] and states[7]["stopped"] and not states[7]["renew_due"]
    assert states[8]["recoverable"] == ["b"] and states[-1]["recoverable"] == ["a", "b"]
    states = run([
        op("claim", "a"), op("start", "a"), op("renew", "a", stop=True, stop_reason="quarantine"),
        op("claim", "b"), op("heartbeat", restart=True), op("start", "b"), op("tick", "a", at_ms=300_000),
        op("finish", "a"), op("finish", "b"),
    ], capacity=2, runner_drain=True, refused=(5,))
    assert states[2]["stopped"] and not states[2]["lost"] and states[2]["stop_reason"] == "quarantine"
    assert states[5]["return_reason"] == "waiting" and states[6]["return_reason"] == "capped"
    assert states[6]["handed_back"] == 2 and states[-1]["restart_ready"]
    states = run([
        op("claim", "a", cannot_resume=True), op("start", "a"), op("heartbeat", restart=True),
        op("tick", "a", at_ms=300_000), op("tick", "a", at_ms=1_200_000),
    ], runner_drain=True)
    assert not states[3]["return_reason"] and states[4]["return_reason"] == "capped"
    states = run([
        op("burst", burst_lease=dict(confirmed_at_ms=1, run_seconds=240)),
        op("claim", "a"), op("start", "a"),
        op("burst", at_ms=75_000, burst_lease=dict(confirmed_at_ms=1, draining=True, run_seconds=0)),
        op("burst", burst_lease=dict(confirmed_at_ms=2, run_seconds=30, draining=True)),
        op("burst", burst_lease=dict(confirmed_at_ms=1, run_seconds=360)),
        op("tick", "a", at_ms=239_999), op("tick", "a", at_ms=240_000),
    ])
    assert states[3]["draining"] and not states[6]["return_reason"] and states[7]["return_reason"] == "capped"
    lost_waiting = run([op("claim", "w"), op("renew", "w", status=409), op("start", "w")], refused=(2,))
    assert lost_waiting[1]["stopped"] and lost_waiting[1]["lost"]
    print("Lifecycle renewal, stop, salvage, restart, burst and worker ownership passed")


def boundaries():
    beginning = [op("claim", "a"), op("start", "a")]
    states = run([*beginning, op("claim", "b", cannot_resume=True), op("start", "b"),
                  op("heartbeat"), op("heartbeat", at_ms=59_000), op("tick", at_ms=60_000),
                  op("tick", "b", at_ms=61_000)], **update, capacity=2, drain_timeout_seconds=60)
    assert not states[5]["return_due"] and states[6]["return_due"] == ["a", "b"]
    assert states[7]["return_reason"] == "capped" and states[7]["handed_back"] == 2
    states = run([*beginning, op("shutdown"), op("heartbeat"), op("heartbeat", desired=""),
                  op("claim", "b"), op("start", "b"), op("tick", "a", at_ms=61_000),
                  op("tick", "a", at_ms=299_999), op("tick", "a", at_ms=300_000)],
                 **update, capacity=2, drain_timeout_seconds=60, refused=(6,))
    assert states[6]["return_reason"] == "waiting"
    assert not states[7]["return_reason"] and not states[8]["return_reason"]
    assert states[9]["return_reason"] == "capped"
    shutdown = run([op("check", at_ms=900_000), op("shutdown", at_ms=900_001),
                    op("check", at_ms=1_740_000, pending_claim=True),
                    op("check", at_ms=1_740_001, pending_claim=True)])
    assert [row["stop_deadline"] for row in shutdown] == [False, False, False, True]
    assert all(row["blocked"] for row in shutdown[1:])
    states = run([*beginning, op("heartbeat"), op("check", at_ms=1_800_000),
                  op("exit", "a"), op("heartbeat", main_busy=True), op("check"),
                  op("heartbeat"), op("check")], **update)
    assert states[3]["pending"] and not states[6]["posts"] and states[8]["posts"] == 1
    # The stale poll saw the sidecar start, then an overlapping launch failed.
    states = run([op("heartbeat"), op("endpoint", state="restarting", to=update["desired"]),
                  op("poll_begin"), op("endpoint", start_code=500), op("check"),
                  op("poll_end"), op("check")], kind="docker", **update)
    assert not states[4]["running"] and states[5]["running"] and states[6]["blocked"]


def sessions():
    states = run([
        op("claim", "a", thread="room", inputs="1"), op("start", "a"), op("finish", "a", background=True),
        op("tick", at_ms=120_000), op("claim", "b", thread="room", inputs="2"), op("start", "b"),
        op("finish", "b"), op("end_ran", "a"), op("tick", at_ms=240_000),
    ])
    assert states[3]["working"] == ["a"] and states[5]["killed"] == [1]
    assert states[7]["parked"][0]["owner"] == "b" and states[8]["killed"] == [1, 2]
    states = run([
        op("claim", "a", thread="lane"), op("start", "a"), op("claim", "b", thread="lane"),
        op("start", "b"), op("finish", "a", blank_failed=True), op("start", "b"),
        op("shutdown"), op("tick", "b", at_ms=300_000), op("finish", "b"),
    ], capacity=2, refused=(3,))
    assert states[4]["killed"] == [1] and not states[4]["parked"]
    assert states[5]["handle"] == 2 and states[7]["return_reason"] == "capped"
    assert states[-1]["restart_ready"] and not states[-1]["parked"]
    parked = [op("claim", "a", thread="one"), op("start", "a"), op("finish", "a", background=True)]
    states = run([*parked, op("tick", at_ms=120_000), op("tick", at_ms=14_520_000)])
    assert states[3]["working"] == ["a"] and states[-1]["killed"] == [1]
    states = run([*parked, op("claim", "b", thread="two", at_ms=1), op("start", "b"),
                  op("finish", "b"), op("shutdown")], keep_limit=1)
    assert states[5]["killed"] == [1] and states[5]["parked"][0]["owner"] == "b"
    assert states[6]["killed"] == [1, 2] and not states[6]["parked"]
    print("Lifecycle keeper expiry, credential clearing, lane exclusion and shutdown passed")


drain_cases()
release_cases()
updates()
reports()
attempts()
boundaries()
sessions()
