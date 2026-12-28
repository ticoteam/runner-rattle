"""Refuse every supported offer in turn, check the public gates, then claim task lanes.

Usage: lane_matrix.py <runner binary> <pinned reference checkout>
"""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time

from negotiation import Endpoint

assert __debug__
here = Path(__file__).resolve().parents[1]
binary = Path(sys.argv[1]).resolve()
contracts = Path(sys.argv[2]) / "contracts/runner"
MAX_POSTS = 20

# capabilities.py compares this order with the pin. The exit forwarders are
# not implemented, so they must never appear on the wire.
block = (here / "src/engine/negotiation.rt").read_text().split("const WIRE:", 1)[1].split("];", 1)[0]
missing = {"browser_exit_v1", "model_exit_v1", "model_exit_claude_v1", "model_exit_codex_v1"}
supported = [name for name in re.findall(r'"([^"]+)"', block) if name not in missing]
assert len(supported) == 37

PI = r"""
import json, os, sys, time
from pathlib import Path
home = Path(os.environ["HOME"])
for line in sys.stdin:
    if json.loads(line)["type"] != "prompt":
        continue
    deadline = time.monotonic() + 40
    while not (home / "release").exists():
        assert time.monotonic() < deadline
        time.sleep(.01)
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
"""


def load(name):
    return json.loads((contracts / name).read_text())


def runner(root, hub, config):
    (root / "projects").mkdir()
    (root / "runner.json").write_text(json.dumps(dict(config, projects_dir="projects", token="synthetic",
                                                      url=f"http://127.0.0.1:{hub.server_port}")))
    Thread(target=hub.serve_forever, daemon=True).start()
    return subprocess.Popen([sys.executable, here / "supervisor.py", "--root", root, "--binary", binary, "run"],
                            stdout=subprocess.DEVNULL)


class Holds(Endpoint):
    """Accept until every offer is present, then refuse one per post."""

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            return self.answer(200, [])
        # The screen offer appears only after this answer.
        self.answer(200, dict(features=dict(screen_v1=True)) if "/runners/desired" in self.path else {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer(200, {})
        accept = dict(features=dict(computer_logins_v1=True, readiness_compute_jobs=True))
        caps = body.pop("capabilities")
        h.latest = caps
        if h.done.is_set() or (h.expect is None and caps != supported):
            return self.answer(200, accept)
        if h.expect is None:
            h.expect = list(caps)
        h.posts += 1
        if caps != h.expect:
            h.problem = ("offers", caps, h.expect)
        elif h.posts > 1 and body != h.rest:
            h.problem = ("other fields changed", body, h.rest)
        if h.problem:
            h.done.set()
            return self.answer(200, accept)
        h.rest = body
        if not caps:
            if h.emptied:
                h.done.set()
                return self.answer(200, accept)
            # Lose this answer. The next heartbeat is built from scratch and
            # must still leave out all of the refused offers.
            h.emptied, h.posts = True, 0
            return self.answer(503, {})
        index = len(caps) // 2
        if h.posts == MAX_POSTS:
            # The runner has spent this heartbeat, so it does not act on
            # this refusal. The next one repeats the same offers.
            h.posts, h.renewed = 0, h.renewed + 1
        else:
            h.refused.append(h.expect.pop(index))
        self.answer(422, dict(error=dict(code="validation",
            detail=f"body.capabilities.{index}: Input should be 'older_v1'")))


def holds():
    config = dict(runner_id="holds", synthetic_accounts=True, synthetic_plans=True, synthetic_acp_plans=True,
                  synthetic_attempt_plans=True, synthetic_events=True, sync_bots=True, synthetic_inbox=True,
                  burst_managed=True, synthetic_burst_checkouts=dict(demo=dict(source="demo", repository="demo/name")),
                  synthetic_browser=True, synthetic_integrations=dict(pages=[]), fake_docker=True,
                  synthetic_screen=True, screen=True, fake_vnc=True,
                  features=dict(computer_logins_v1=True, readiness_compute_jobs=True),
                  job_probe=dict(objects=[], work_bytes=65536, docker_bytes=1048576, in_slice=True))
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, (
            ThreadingHTTPServer(("127.0.0.1", 0), Holds)) as hub:
        hub.latest, hub.expect, hub.rest, hub.refused = [], None, None, []
        hub.posts, hub.renewed, hub.emptied, hub.problem, hub.done = 0, 0, False, None, Event()
        proc = runner(Path(tmp), hub, config)
        try:
            assert hub.done.wait(30), (proc.poll(), set(supported) ^ set(hub.latest), hub.refused)
            assert hub.problem is None, hub.problem
            assert sorted(hub.refused) == sorted(supported) and hub.renewed == 1
        finally:
            proc.terminate()
            code = proc.wait(timeout=10)
            hub.shutdown()
        assert code == 0
    print("Held", len(supported), "offers one at a time across three heartbeats", flush=True)


def gates():
    """An older hub may refuse only offers that the public contract gates."""
    wire = load("wire.json")
    retired = set(wire["retired"].get("heartbeat.request.capabilities[]", {}).get("values", []))

    def takes(name):
        row = load(name)["$defs"]["Heartbeat"]["properties"]["capabilities"]
        return set(row["items"]["enum"]), row["maxItems"]

    current, limit = takes("requests.json")
    assert set(supported) <= current and len(supported) <= limit
    kept = sorted(path.parent.name for path in (contracts / "releases").glob("*/requests.json"))
    assert kept
    for release in kept:
        known, _ = takes(f"releases/{release}/requests.json")
        refused = [name for name in supported if name not in known - retired]
        for name in refused:
            assert f'heartbeat.request.capabilities[]="{name}"' in wire["gated"], (release, name)
        assert known - retired <= current, (release, known - retired - current)
        print("Gated for", release, " ".join(refused), flush=True)
    return kept


def turns():
    """Claims in the public shape, without the server's lane unless named."""
    sample = load("fixtures/claim.attempt.json")["answer"]["attempt"]
    shared = {key: sample[key] for key in ("conversation", "message", "generation", "principal", "lease_seconds")}
    rows = [
        ("own", "ops", dict(task=dict(id="t1")), "task:t1"),
        ("named", "ops", dict(lane="task:t9"), "task:t9"),
        ("child", "ops", dict(task=dict(id="t2", session_task_id="root")), "task:root"),
        ("chat", "ops", {}, "main"),
        ("other", "qa", dict(task=dict(id="t1")), "task:t1"),
    ]
    found = []
    for aid, bot, fields, lane in rows:
        room = dict(shared["conversation"], id="room-" + aid, root_id="room-" + aid)
        message = dict(shared["message"], id="message-" + aid, conversation_id=room["id"], body=aid)
        found.append((dict(shared, id=aid, bot=bot, prompt=aid, conversation=room, message=message,
                           config=dict(runtime="pi"), **fields), f"{bot}|{lane}"))
    return found


class Lanes(Endpoint):
    def do_GET(self):
        self.answer(200, [])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        if self.path.endswith("/runners/heartbeat"):
            h.beats.append(body["capabilities"])
            if "task_lanes_v2" in body["capabilities"]:
                index = body["capabilities"].index("task_lanes_v2")
                return self.answer(422, dict(error=dict(code="validation",
                    detail=f"body.capabilities.{index}: Input should be 'older_v1'")))
            return self.answer(200, dict(turns_at_once=6))
        if self.path.endswith("/jobs/claim"):
            h.claims.append((self.headers.get("Idempotency-Key"), body))
            if h.queue:
                return self.answer(200, dict(attempt=h.queue.pop(0)))
            if "busy_lanes" in body:
                return self.answer(422, dict(error=dict(code="validation",
                    detail="body.busy_lanes: Extra inputs are not permitted")))
            return self.answer(200, {})
        aid = self.path.split("/")[-2]
        if self.path.endswith("/events"):
            return self.answer(200, dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            h.done[aid] = body["outcome"]
        self.answer(200, {})


def fits(body, schema):
    """Check one claim against the few JSON Schema rules its fields use."""
    assert schema["additionalProperties"] is False and set(body) <= set(schema["properties"]), body
    for key, value in body.items():
        rule = schema["properties"][key]
        if isinstance(value, list):
            rule, = [r for r in rule["anyOf"] if r["type"] == "array"]
            item = rule["items"]
            assert len(value) <= rule["maxItems"], (key, value)
            assert all(isinstance(v, str) and item["minLength"] <= len(v) <= item["maxLength"]
                       for v in value), (key, value)
        else:
            assert rule["type"] == "boolean" and isinstance(value, bool), (key, value)


def lanes(releases):
    jobs = turns()
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, (
            ThreadingHTTPServer(("127.0.0.1", 0), Lanes)) as hub:
        root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        hub.queue, hub.claims, hub.beats, hub.done = [row for row, _ in jobs], [], [], {}
        proc = runner(root, hub, dict(runner_id="matrix", capacity=6))

        def wait(what, check):
            until = time.monotonic() + 20
            while not check():
                assert proc.poll() is None and time.monotonic() < until, (what, hub.claims[-3:], hub.done)
                time.sleep(.02)

        n = len(jobs)
        try:
            wait("legacy claim", lambda: len(hub.claims) >= n + 2)
            assert not hub.done
            (root / "release").touch()
            wait("completions", lambda: len(hub.done) == n)
            wait("idle claim", lambda: hub.claims[-1][1].get("busy_bots") == [])
        finally:
            (root / "release").touch()
            proc.terminate()
            code = proc.wait(timeout=10)
            hub.shutdown()
        assert code == 0
    assert set(hub.done.values()) == {"completed"}, hub.done
    # Losing the heartbeat offer leaves the claim's own lane field alone.
    first, *later = hub.beats
    assert "task_lanes_v2" in first and later
    assert all(row == [name for name in first if name != "task_lanes_v2"] for row in later)
    names = [name for _, name in jobs]
    for i in range(n + 1):
        assert hub.claims[i][1] == dict(next_run=True, busy_bots=[], busy_lanes=sorted(names[:i])), hub.claims[i]
    # The refused claim goes again by bot under a new key, and lanes stay off.
    assert hub.claims[n + 1][1] == dict(next_run=True, busy_bots=["ops", "qa"])
    assert hub.claims[n + 1][0] and hub.claims[n + 1][0] != hub.claims[n][0]
    assert all("busy_lanes" not in body for _, body in hub.claims[n + 1:])
    for name in ["requests.json", *(f"releases/{release}/requests.json" for release in releases)]:
        schema = load(name)["$defs"]["Claim"]
        for _, body in hub.claims:
            fits(body, schema)
    print("Task lanes", " ".join(names), "then claims by bot after a lane refusal", flush=True)


if __name__ == "__main__":
    holds()
    lanes(gates())
