"""A kept Codex worker owns its inert plan marker through its exit."""
import json
from pathlib import Path
import sys
import tempfile
import threading

TESTS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TESTS), str(TESTS / "lifecycle")]
from codex_child import CHILD
from fixture_http import Fixture, ReplyHandler

PLANS = [("first", 1), ("second", 1), ("third", 2), ("fourth", 2)]


def claim(name, revision):
    row = dict(id="fixture-kept", kind="codex_login", runtime="codex", synthetic=True, revision=revision)
    return dict(id=name, bot="kept", thread_id="kept-thread", prompt=name, lease_seconds=60,
                config=dict(runtime="codex"), synthetic_lease=True, run_timings=True, run_timings_turn=True,
                subscriptions=[dict(row, source="agent")], attempt_credential_required=True,
                attempt_credential=dict(row, billing="subscription"))


class Hub(ReplyHandler):
    def do_GET(self):
        self.reply([])

    def do_POST(self):
        h = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.reply(dict(turns_at_once=1))
        if op == "claim" and len(h.done) == h.index < len(PLANS):
            name, revision = PLANS[h.index]
            h.index += 1
            return self.reply(dict(attempt=claim(name, revision)))
        if op == "events":
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "inputs":
            return self.reply(dict(messages=[]))
        if op == "complete":
            assert aid not in h.done and data["outcome"] == "completed", (aid, data.get("outcome"))
            if aid == "third":
                # A changed marker inode at the same path must block reuse.
                [slot] = (h.root / "state-kept").glob("attempt-plan-*")
                marker = slot / "fixture-format"
                marker.rename(slot / "saved")
                marker.write_text("attempt")
                h.replaced = slot
            h.done[aid] = data["timings"]["warm"]
            self.reply({})
            if len(h.done) == len(PLANS):
                h.finished.set()
            return
        self.reply({})


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temp, \
        Fixture(("127.0.0.1", 0), Hub) as hub:
    root = hub.root = Path(temp)
    folder = root / "fake"
    folder.mkdir()
    (folder / "codex.py").write_text(CHILD)
    (folder / "check-slot").touch()
    for name, _ in PLANS:
        (folder / (name + ".go")).touch()
    hub.done, hub.index, hub.finished = {}, 0, threading.Event()
    config = dict(runner_id="kept", capacity=1, url=f"http://127.0.0.1:{hub.server_port}",
                  projects_dir="projects", keep_warm=True, synthetic_accounts=True,
                  synthetic_plans=True, synthetic_attempt_plans=True)
    (root / "runner.json").write_text(json.dumps(config))
    args = [sys.executable, TESTS.parent / "supervisor.py", "--root", root,
            "--binary", Path(sys.argv[1]).resolve(), "run"]
    with hub.run(args, "managed codex"):
        assert hub.finished.wait(35), (hub.index, hub.done)
    assert hub.done == dict(first=False, second=True, third=False, fourth=False), hub.done
    rows = [json.loads(line) for line in (folder / "trace").read_text().splitlines()]
    slots = [row[2:] for row in rows if row[1] == "slot"]
    assert [row[1] for row in slots] == [name for name, _ in PLANS]
    assert len({row[0] for row in slots}) == len({row[2] for row in slots}) == 3
    assert slots[0][0] == slots[1][0] and slots[0][2:] == slots[1][2:]
    assert list((root / "state-kept").glob("attempt-plan-*")) == [hub.replaced]
    assert (hub.replaced / "fixture-format").read_text() == (hub.replaced / "saved").read_text() == "attempt"
    print("managed Codex kept one plan home, replaced on revision and changed inode, left foreign files alone")
