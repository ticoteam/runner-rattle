"""Replay rollback responses against the real heartbeat client."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread, Event
import json
import subprocess
import sys
import tempfile

assert __debug__
BOTS = ["oak", "pine", "ash", "elm"]


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.answer(200, [dict(bot=b, runner_id="older") for b in BOTS])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        if self.path.endswith("/heartbeat"):
            h.beats.append(data)
            i = len(h.beats)
            extra = ": Extra inputs are not permitted"
            if i == 1:
                return self.answer(413, {})
            errors = {2: "body.capabilities.0: unknown; body.capabilities[2]: unknown",
                      3: "body.capacity: too high",
                      4: "body.readiness.StructuredReadiness.isolated" + extra,
                      5: "body.profiles.0.runtimes.pi.weekly" + extra,
                      6: "body.worktrees.0.backed_up" + extra,
                      7: "body.compute_running" + extra}
            if i in errors:
                return self.answer(422, dict(error=dict(code="validation", detail=errors[i])))
            self.answer(200, {"turns_at_once": 1, "subscription_accounts": True})
            if i >= 9:
                h.done.set()
        else:
            if self.path.endswith("/claim") and len(h.beats) < 8:
                h.premature = True
            self.answer(200, {})


def run(root, binary, hub):
    hub.beats, hub.premature, hub.done = [], False, Event()
    Thread(target=hub.serve_forever, daemon=True).start()
    for bot in BOTS:
        folder = root / "projects" / ("bot-" + bot)
        folder.mkdir(parents=True)
        (folder / "AGENTS.md").write_text("rules for " + bot)
    week = dict(used_percent=1, reported_at="2026-01-01T00:00:00Z")
    short = dict(week, used_percent=2)
    reports = dict(profiles=[dict(runtimes=dict(pi=dict(weekly=week, five_hour=short)))],
                   worktrees=[dict(link_id="abc", state="present", backed_up="a" * 40)])
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="older", token="synthetic",
               projects_dir="projects", capacity=64, fixture_reports=reports,
               features=dict(readiness_compute_jobs=True))
    (root / "runner.json").write_text(json.dumps(cfg))
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                             "--root", root, "--binary", binary, "run"], stdout=subprocess.DEVNULL)
    try:
        assert hub.done.wait(15), (len(hub.beats), proc.poll())
        assert not hub.premature
        first, split, *rest = hub.beats
        caps = first["capabilities"]
        assert len(caps) >= 4
        reduced = [name for i, name in enumerate(caps) if i not in (0, 2)]
        assert all(beat["capabilities"] == reduced for beat in rest)
        assert first["capacity"] == 64 and hub.beats[3]["capacity"] == 32
        accepted, next_page = hub.beats[7:9]
        assert first["profiles"] == [dict(runtimes=dict(pi=dict(weekly=week)))]
        assert accepted["profiles"] == [dict(runtimes=dict(pi={}))]
        assert next_page["profiles"] == [dict(runtimes=dict(pi=dict(five_hour=short)))]
        for beat in (accepted, next_page):
            assert "compute_running" not in beat
            assert "isolated" not in beat["readiness"]
            assert beat["worktrees"] == [dict(link_id="abc", state="present")]
        assert len(split["agent_instructions"]) == 2
        assert split["agent_instructions"] == accepted["agent_instructions"]
        assert not set(accepted["agent_instructions"]).intersection(next_page["agent_instructions"])
        assert accepted["agent_instructions"] | next_page["agent_instructions"] == first["agent_instructions"]
        assert sorted(first["agent_instructions"]) == sorted(BOTS)
        print("Heartbeat negotiation retained accepted fields and published each half once")
    finally:
        proc.terminate()
        assert proc.wait(timeout=10) == 0
        hub.shutdown()


class Mixed(Endpoint):
    def do_GET(self):
        if self.path.endswith("/assignments"):
            self.server.reads += 1
        self.answer(200, [])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        if self.path.endswith("/heartbeat"):
            h.beats.append((body, h.reads))
            i = len(h.beats)
            capacity = "body.capacity: too high"
            stamp = capacity + "; body.worktrees.0.backed_up: extra"
            errors = [stamp + "; body.capabilities.0: unknown; body.capabilities[2]: unknown", stamp, capacity]
            if i <= 3:
                return self.answer(422, dict(error=dict(code="validation", detail=errors[i-1])))
            self.answer(200, dict(start_places=True))
            if i >= 5:
                h.done.set()
            return
        if self.path.endswith("/jobs/claim"):
            h.claims.append((body, self.headers.get("Idempotency-Key"), len(h.beats)))
            if len(h.claims) == 1:
                return self.answer(422, dict(error=dict(code="validation",
                    detail="body.start_places: Extra inputs are not permitted")))
        self.answer(200, {})


def mixed(root, binary, hub):
    hub.beats, hub.claims, hub.reads, hub.done = [], [], 0, Event()
    Thread(target=hub.serve_forever, daemon=True).start()
    stamp = dict(link_id="abc", state="present", backed_up="a"*40)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="mixed", token="synthetic",
               projects_dir="projects", capacity=64, fixture_reports=dict(worktrees=[stamp]))
    (root / "runner.json").write_text(json.dumps(cfg))
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                             "--root", root, "--binary", binary, "run"], stdout=subprocess.DEVNULL)
    try:
        assert hub.done.wait(20), (len(hub.beats), proc.poll())
        first, caps_only, unstamped, capped, fresh = [body for body, _ in hub.beats[:5]]
        assert [n for _, n in hub.beats[:5]] == [1,1,1,1,2]
        caps = first["capabilities"]
        assert len(caps) >= 4 and first["worktrees"] == [stamp] and first["capacity"] == 64
        held = [cap for i, cap in enumerate(caps) if i not in (0, 2)]
        assert caps_only == dict(first, capabilities=held)
        bare = [dict(link_id="abc", state="present")]
        assert unstamped == dict(caps_only, worktrees=bare)
        assert capped == dict(unstamped, capacity=32)
        assert fresh["capacity"] == 64 and fresh["capabilities"] == held and fresh["worktrees"] == bare
        print("Heartbeat 422 order", [(row["capacity"], len(row["capabilities"]),
            "backed_up" in row["worktrees"][0], n) for row,n in hub.beats[:5]], flush=True)
        claims = hub.claims[:3]
        assert len(claims) == 3 and all(key and n == 4 for _,key,n in claims)
        assert len({key for _,key,_ in claims}) == 3
        plain = dict(next_run=True, busy_bots=[])
        assert [row for row,_,_ in claims] == [dict(plain, busy_lanes=[], start_places=True),
                                                plain, dict(plain, busy_lanes=[])]
        print("Claim rollback retried without lanes once and retained lanes for the next claim")
    finally:
        proc.terminate()
        assert proc.wait(timeout=10) == 0
        hub.shutdown()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            run(Path(tmp), Path(sys.argv[1]).resolve(), server)
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Mixed) as server:
            mixed(Path(tmp), Path(sys.argv[1]).resolve(), server)
