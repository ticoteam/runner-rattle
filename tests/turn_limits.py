"""Attribution using generated scope events and an actual warm synthetic child."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

from restart import Endpoint

assert __debug__
USER = "user.slice/user-1000.slice/user@1000.service"
BUS = "unix:path=/fixture/bus"
# Launches that carry runner-bound scope arguments.
BOUND = ("bound", "loose", "misplaced", "unbound", "unstarted")
PI = r'''
import json, os, sys
from pathlib import Path
home = Path.home()
scope = os.environ["TICO_FIXTURE_SCOPE"]
pid = os.getpid()
with (home / "launches").open("a") as f:
    print(scope, pid, os.environ["TICO_FIXTURE_MEMORY_MAX"], os.environ.get("TICO_FIXTURE_CPU_USEC", "none"), file=f)
stem = home / "state-budget" / f"{scope}-{pid}.scope"


def manager(runner=None, folder=None):
    """Record what a user manager would be asked, without contacting one."""
    _, _, memory, quota, service, bus, *parent, _ = launch
    user = "user.slice/user-1000.slice/user@1000.service"
    props = [["PIDs", "au", "1", str(pid)], ["MemoryMax", "t", memory], ["OOMPolicy", "s", "stop"],
             ["BindsTo", "as", "1", runner or service], ["Description", "s", "Tico turn"]]
    if quota != "0":
        props.append(["CPUQuotaPerSecUSec", "t", quota])
    if parent:
        props.append(["Slice", "s", *parent])
    request = [f"--address={bus}", "--timeout=5", "call", "org.freedesktop.systemd1",
               "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager", "StartTransientUnit",
               "ssa(sv)a(sa(sv))", stem.name, "fail", str(len(props)), *sum(props, []), "0"]
    folder = folder or ("tico.slice/" + parent[0] if parent else "app.slice")
    Path(f"{stem}.start").write_text(json.dumps(request))
    Path(f"{stem}.cgroup").write_text(f"0::/{user}/{folder}/{stem.name}\n")


launch = json.loads(os.environ.get("TICO_FIXTURE_LAUNCH", "null"))
if launch:
    (home / "wrapper").write_text(json.dumps(launch))
    manager()
for line in sys.stdin:
    if json.loads(line)["type"] != "prompt":
        continue
    if not (home / "second").exists():
        msg = dict(role="assistant", content="first")
    else:
        mode = (home / "second").read_text()
        d = home / "state-budget"
        target = d / f"{scope}-{pid}.scope.events"
        other = d / f"{scope}-{pid + 1}.scope.events"
        other.write_text("oom_kill 1\n")
        if mode == "link":
            target.symlink_to(other.name)
        elif mode == "wrong":
            target.write_text("oom 1\noom_group_kill 1\noom_kill 0\n")
        else:
            target.write_text("high 0\noom_kill 1\n")
        if mode == "misplaced":
            manager(folder="app.slice")
        elif mode == "unbound":
            manager(runner="other.service")
        elif mode == "unstarted":
            Path(f"{stem}.start").unlink()
        msg = dict(role="assistant", stopReason="error", errorMessage="usage limit")
    print(json.dumps(dict(type="message_end", message=msg)), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
'''


class Hub(Endpoint):
    def do_POST(self):
        h = self.server
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1, start_places=True))
        if op == "start-place":
            h.places[aid].append(req)
            return self.answer(dict(reserved=True))
        if op == "claim" and len(h.claimed) < h.ready:
            key = ("warm-1", "next-2")[len(h.claimed)]
            h.claimed.append(key)
            return self.answer(dict(attempt=dict(id=key, bot="demo", thread_id="session-demo",
                config=dict(runtime="pi"), lease_seconds=90, start_reservation_seconds=180,
                fixture_environment={"TICO_FIXTURE_SCOPE": "spoofed", "TICO_FIXTURE_LAUNCH": "spoofed"}, prompt="hello")))
        if op == "started":
            h.started.append(aid)
        if op == "events":
            h.events[aid].extend(req["events"])
            return self.answer(dict(ack_seq=req["events"][-1]["seq"]))
        if op == "complete":
            h.done.append((aid, req))
        self.answer({})


def run(binary, mode):
    with TemporaryDirectory(prefix="runner-rattle-budget-", dir="/tmp") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as h:
        root = Path(temp)
        h.claimed, h.started, h.done, h.ready = [], [], [], 1
        h.events = {"warm-1": [], "next-2": []}
        h.places = {"warm-1": [], "next-2": []}
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        limits = dict(ram_bytes=16 << 30, cores=8)
        if mode == "invalid":
            limits["TICO_TURN_MEMORY_MAX"] = "3M"
        if mode in BOUND:
            work = f"{USER}/tico.slice/tico-work.slice"
            limits.update(runner_unit="tico-bot.service", bus_address=BUS,
                runner_cgroup=f"0::/{USER}/app.slice/tico-bot.service\n",
                probe_cgroup=f"0::/{work}/tico-turn-probe-1.scope\n",
                slices={work: {"memory.max": "8589934592\n", "pids.max": "16384\n",
                               "memory.swap.max": "4096\n" if mode == "loose" else "0\n"}})
        if mode == "loose":
            limits["TICO_TURN_CPU_QUOTA"] = "off"
        (root / "runner.json").write_text(json.dumps(dict(runner_id="budget", capacity=1,
            projects_dir="projects", url=f"http://127.0.0.1:{h.server_port}", keep_warm=True,
            synthetic_turn_limits=limits, features=dict(turn_memory_limit=mode != "legacy", run_failure=True))))
        Thread(target=h.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
            "--root", root, "--binary", binary, "run"], stdout=subprocess.DEVNULL)
        try:
            for i in range(1 if mode == "invalid" else 2):
                if i:
                    (root / "second").write_text(mode)
                    h.ready = 2
                deadline = time.monotonic() + 12
                while len(h.done) <= i:
                    assert proc.poll() is None and time.monotonic() < deadline, (mode, h.started, h.done)
                    time.sleep(.02)
            proc.terminate()
            assert proc.wait(timeout=10) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            h.shutdown()
        assert [aid for aid, _ in h.done] == h.claimed
        db = root / "state-budget/runner.sqlite"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
            for aid, result in h.done:
                phase, ack, saved = state.execute(
                    "SELECT phase,ack,completion FROM attempts WHERE id=?", (aid,)).fetchone()
                assert (phase, ack) == ("synced", result["last_seq"])
                assert json.loads(saved).get("failure") == result.get("failure")
                assert [e["seq"] for e in h.events[aid]] == list(range(1, ack + 1))
        if mode == "invalid":
            assert not h.started and not (root / "launches").exists()
            assert result["outcome"] == "failed" and "TICO_TURN_MEMORY_MAX" in result["text"], result
            assert not result.get("retryable") and not h.places["warm-1"]
            assert any(e["kind"] == "error" and "TICO_TURN_MEMORY_MAX" in json.dumps(e)
                       for e in h.events["warm-1"])
            return
        assert h.started == ["warm-1", "next-2"] and h.done[0][1]["outcome"] == "completed", (
            h.places, h.started, h.done)
        assert any(row.get("harness_allocated") for row in h.places["next-2"]), h.places
        launch, = (root / "launches").read_text().splitlines()
        scope, pid, memory, quota = launch.split()
        assert (scope, int(memory), quota) == ("tico-turn-warm1", (16 << 30) // 10 * 6,
                                               "none" if mode == "loose" else "6000000")
        if mode in BOUND:
            parent = [] if mode == "loose" else ["tico-work.slice"]
            assert json.loads((root / "wrapper").read_text()) == [
                "--turn-scope", "fixture-busctl", memory, "0" if mode == "loose" else quota,
                "tico-bot.service", BUS, *parent, "--"]
        else:
            assert not (root / "wrapper").exists()
        assert (db.parent / f"{scope}-{pid}.scope.events").exists()
        notes = [e["payload"] for e in h.events["next-2"] if e["kind"] == "diagnostic"
                 and e["payload"].get("category") == "turn_memory_limit"]
        print("turn budget", mode, result, notes, flush=True)
        assert result["outcome"] == "failed"
        if mode in ("wrong", "link", "misplaced", "unbound", "unstarted"):
            assert not notes and result["limited"]
        else:
            assert not result.get("limited") and len(notes) == 1
            assert notes[0]["end_reason"].startswith("This turn used more than 9.6 GB")
            if mode == "legacy":
                assert "failure" not in result
            else:
                assert result["failure"] == dict(kind="turn_memory_limit", code=None,
                                                  capacity=False, retryable=None)


for scenario in ("warm", "legacy", "wrong", "link", "invalid", *BOUND):
    run(Path(sys.argv[1]).resolve(), scenario)
print("PASS Linux budget attribution, warm PID, feature hold, unrelated scope, symlink, invalid limit, "
      "runner-bound arguments, parent slice fallback and unmatched scope receipts")
