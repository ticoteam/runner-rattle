"""A lazy launch failure must never acquire two start acknowledgements."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from restart import Endpoint


def observe():
    source = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    action = supervisor.Processes.action

    def trace(self, request):
        reply = action(self, request)
        if request["op"] == "spawn":
            with (self.root / "calls").open("a") as file:
                print(request["id"], request["provider"], "refused" if "error" in reply else "allocated", file=file)
        return reply

    supervisor.Processes.action = trace
    return supervisor.main()


PI = """
import json, sys
for line in sys.stdin:
    req = json.loads(line)
    assert req["type"] == "prompt"
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="restored"))), flush=True)
    print(json.dumps(dict(type="agent_settled")), flush=True)
    sys.stdin.read()
    break
"""
CLAUDE = """
import json, sys
assert json.loads(sys.stdin.readline())["type"] == "user"
sys.exit(2)
"""
CASES = ("cold", "reserved", "allocated")


class Hub(Endpoint):
    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        aid, op = self.path.split("/")[-2:]
        if op == "heartbeat":
            return self.answer(dict(turns_at_once=1))
        if op == "claim" and hub.count == len(hub.done) and hub.count < len(CASES):
            key = CASES[hub.count]
            hub.count += 1
            if key == "allocated":
                (hub.root / "fake/claude.py").write_text(CLAUDE)
            job = dict(id=key, bot=key, lease_seconds=120, start_reservation_seconds=180, prompt="Next",
                       config=dict(runtime="claude", harness="claude", model="fixture-primary",
                                   fallback=dict(harness="pi", model="fixture-fallback")))
            if key == "reserved":
                job["start_reserved"] = True
            return self.answer(dict(attempt=job))
        if op in ("start-place", "started"):
            hub.trace[aid].append((op, data))
            return self.answer(dict(reserved=True) if op == "start-place" else {})
        if op == "events":
            hub.rows[aid].extend(data["events"])
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if op == "complete":
            hub.done[aid] = data
            if len(hub.done) == len(CASES):
                hub.finished.set()
        self.answer({})


def exercise(binary):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-lazy-", dir="/tmp") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        root = hub.root = Path(tmp)
        (root / "fake").mkdir()
        (root / "fake/pi.py").write_text(PI)
        (root / "runner.json").write_text(json.dumps(dict(runner_id="lazy", capacity=1,
            url=f"http://127.0.0.1:{hub.server_port}")))
        hub.count, hub.done, hub.finished = 0, {}, threading.Event()
        hub.trace, hub.rows = ({key: [] for key in CASES} for _ in range(2))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, __file__, "--observe", "--root", root,
                                 "--binary", binary, "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(25), (proc.poll(), list(hub.done), hub.count)
        finally:
            proc.terminate()
            assert proc.wait(timeout=12) == 0
            hub.shutdown()
        calls = (root / "calls").read_text().splitlines()
        for key in CASES:
            ops = [op for op, _ in hub.trace[key]]
            assert ops == ([] if key == "reserved" else ["start-place"]) + ["started"], (key, ops)
            assert not hub.trace[key][-1][1].get("harness_allocated")
            result = hub.done[key]
            seen = [line.split(" ", 1)[1] for line in calls if line.startswith("turn-" + key + " ")]
            print("lazy", key, seen, ops, result["outcome"], flush=True)
            if key == "allocated":
                assert seen == ["claude allocated"] and not result.get("fallback")
                assert result["outcome"] == "failed"
            else:
                assert seen == ["claude refused", "pi allocated"]
                assert result["outcome"] == "completed" and result["fallback"] == "pi"
                assert result["text"] == "restored" and not result.get("primary_limited")
                assert any(row["kind"] == "diagnostic" for row in hub.rows[key])


if __name__ == "__main__":
    if sys.argv[1] == "--observe":
        del sys.argv[1]
        sys.exit(observe())
    exercise(sys.argv[1])
