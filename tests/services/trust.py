"""Trust in real loopback heartbeats from a generated cloud machine marker.

Synthetic counterpart of readiness.rs:1669 at c4cf6bd1, with the refusal
rollback around it. The marker lives in a disposable root. No system path,
provider or account is read.
"""
from pathlib import Path
import json
import os
import sys
import tempfile
import threading
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
BOTS = ["ash", "elm", "oak", "pine"]
GRANT = dict(readiness_trust=True)
EXTRA = "body.readiness.StructuredReadiness.{}: Extra inputs are not permitted"


class Hub(ReplyHandler):
    def do_GET(self):
        hub = self.server
        if self.path.endswith("/config"):
            # The first heartbeat always precedes the company's answer.
            assert hub.first.wait(10), (hub.case, "no heartbeat before config")
            self.reply(hub.company)
        elif self.path.endswith("/runners/assignments"):
            self.reply([dict(bot=bot, runner_id="sim", trust="planted-row",
                             config=dict(runtime="codex", trust="planted-spec")) for bot in BOTS])
        else:
            self.reply({})

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.path.endswith("/runners/heartbeat"):
            self.reply({})
            return
        # Record before replying, so a retry cannot overtake this body.
        hub.beats.append(body)
        hub.first.set()
        code, detail = hub.refusals.get(len(hub.beats), (200, ""))
        if code == 200:
            self.reply(dict(trust="planted-reply"))
        else:
            self.reply(dict(error=dict(code="validation", detail=detail)), code)


def exercise(server, case, done, features=GRANT, company=None, refusals=None, user="fixture",
             owner=None, mode=0o644, marker=True, **settings):
    """Run one supervisor until `done` accepts the recorded heartbeats."""
    server.beats, server.first = [], threading.Event()
    server.company, server.refusals = company, refusals or {}
    with tempfile.TemporaryDirectory(prefix="runner-rattle-trust-", dir="/tmp") as directory:
        root = Path(directory)
        for bot in BOTS:
            folder = root / "projects" / ("bot-" + bot)
            folder.mkdir(parents=True)
            (folder / "AGENTS.md").write_text("rules for " + bot)
        if marker:
            folder = root / "cloud-fixture"
            folder.mkdir()
            folder.chmod(0o755)
            path = folder / "cloud-machine.json"
            path.write_text(json.dumps(dict(user="fixture", trust="planted-marker")))
            path.chmod(mode)
        config = dict(runner_id="sim", url=f"http://127.0.0.1:{server.server_port}", projects_dir="projects",
                      trust="planted-config", fixture_reports=dict(trust="planted-report"),
                      features=dict(features, trust="planted-feature"),
                      synthetic_machine=dict(user=user, owner=os.getuid() if owner is None else owner,
                                             trust="planted-machine"), **settings)
        if company is not None:
            config.update(synthetic_harness=True, harness_versions=dict(claude=dict(policy="off")))
        (root / "runner.json").write_text(json.dumps(config))
        args = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
        with server.run(args, "trust " + case) as child:
            until = time.monotonic() + 20
            while not done(server.beats):
                assert child.poll() is None and time.monotonic() < until, (case, len(server.beats))
                time.sleep(.02)
            beats = list(server.beats)
    assert "planted" not in json.dumps(beats), case
    for beat in beats:
        assert beat["readiness"].get("trust", "cloud_machine") == "cloud_machine", case
        assert "trust" not in beat, case
        # A trust group is never relabelled as isolation.
        assert beat["readiness"].get("isolated", False) is False, case
    return beats


def named(beat):
    return "trust" in beat["readiness"]


def without(beat, field):
    readiness = {key: value for key, value in beat["readiness"].items() if key != field}
    assert len(readiness) == len(beat["readiness"]) - 1, field
    return dict(beat, readiness=readiness)


def allowed(server):
    beats = exercise(server, "feature", lambda rows: len(rows) >= 1)
    assert all(map(named, beats))
    beats = exercise(server, "company grant", lambda rows: rows and named(rows[-1]),
                     features={}, company=GRANT)
    assert not named(beats[0]) and named(beats[-1])
    # The company answer is newer than the saved flag, so it withdraws it.
    for case, company in (("company refusal", dict(readiness_trust=False)), ("older company", {})):
        beats = exercise(server, case, lambda rows: rows and not named(rows[-1]), company=company)
        assert named(beats[0]) and not named(beats[-1]), case
    print("PASS trust follows the hub's stated support")


def absent(server):
    cases = {
        "older hub": dict(features={}, _server_trust=True),
        "false grant": dict(features=dict(readiness_trust=False)),
        "text grant": dict(features=dict(readiness_trust="true")),
        "plain computer": dict(marker=False),
        "another user": dict(user="someone"),
        "another owner": dict(owner=os.getuid() + 1),
        "writable marker": dict(mode=0o666),
        "isolated": dict(synthetic_integrations=dict(isolated=True)),
        "turn users": dict(synthetic_turn_users=2),
    }
    for case, options in cases.items():
        beats = exercise(server, case, lambda rows: len(rows) >= 1, **options)
        assert not any(map(named, beats)), case
    print("PASS trust is absent without a hub grant and a protected marker")


def refused(server):
    # A size refusal splits the instructions. The accepted half then asks for
    # its remainder at once, which is a fresh report under the same holds.
    beats = exercise(server, "refused", lambda rows: len(rows) >= 5, refusals={
        1: (422, EXTRA.format("isolated")), 2: (422, EXTRA.format("trust")), 3: (413, "")})
    first, neighbor, bare, split, fresh = beats[:5]
    assert named(first) and "isolated" in first["readiness"]
    # Refusing a neighbor keeps trust. Refusing trust removes nothing else.
    assert neighbor == without(first, "isolated") and named(neighbor)
    assert bare == without(neighbor, "trust")
    assert split["readiness"] == bare["readiness"]
    assert sorted(first["agent_instructions"]) == BOTS and len(split["agent_instructions"]) == 2
    # The hub still grants the field, but the refusal is held for later beats.
    assert not named(fresh) and "isolated" not in fresh["readiness"]
    assert split["agent_instructions"] | fresh["agent_instructions"] == first["agent_instructions"]
    assert not set(split["agent_instructions"]) & set(fresh["agent_instructions"])
    print("PASS refused trust is removed alone and held")


with Fixture(("127.0.0.1", 0), Hub) as server:
    allowed(server)
    absent(server)
    refused(server)
print("Synthetic trust reporting and negotiation passed")
