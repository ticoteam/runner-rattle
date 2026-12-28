"""Clock-controlled Linux sample parsing and supervised admission over real loopback HTTP."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
from restart import PI, Endpoint

assert __debug__
binary = Path(sys.argv[1]).resolve()
epoch = 1_704_067_200
minute = 60_000
hour = 60 * minute


def replay(*samples):
    req = json.dumps(dict(samples=samples, epoch=epoch)) + "\n"
    return json.loads(subprocess.check_output([binary, "--health"], text=True, input=req, timeout=10))


def idle():
    ps = "\n".join(["50 1 01:03 /box/odd<>-name", "10 2048 02:03 odd-name",
                    "49.99 2097151 03:00 low", "0 2097152 03:00 memory",
                    "300 1 03:20 codex", "200 1 00:59 newborn", "260 1 12:00 taskcli",
                    "bad 10 00:39 missing", "42 not-available 02:03 worker"])
    sample = dict(ps=ps, docker_stats="compute\t60%\t1.5GiB / 5GiB\nquiet\t0%\t5MB / 2GB", exclude=["taskcli"])
    first, second, empty, skipped, again = replay(*[
        dict(at_ms=minute + i*hour, **(sample if i != 2 else {})) for i in range(5)])
    assert first["idle"] == dict(sampled_at="2024-01-01T00:01:00+00:00", busy=[])
    expected = [dict(name="container:compute", cpu=60, mb=1536),
                dict(name="process:odd-name", cpu=50, mb=2), dict(name="process:memory", cpu=0, mb=2048)]
    assert second["idle"]["busy"] == again["idle"]["busy"] == expected
    assert empty["idle"]["busy"] == skipped["idle"]["busy"] == []
    rows = "\n".join(f"{n} 123 01:00 worker{n}" for n in range(50, 110))
    _, report = replay(dict(at_ms=minute, ps=rows), dict(at_ms=minute + hour, ps=rows))
    assert [v["cpu"] for v in report["idle"]["busy"]] == list(range(109, 59, -1))


def mem(free):
    return f"MemTotal: 1000 kB\nMemAvailable: {free} kB\nSwapTotal: 20 kB\nSwapFree: 3 kB"


def proc(pid, start, user):
    fields = ["S"] + ["0"]*21
    fields[11], fields[19], fields[21] = str(user), str(start), "7"
    return f"{pid} (/bin/worker+) " + " ".join(fields)


def rates():
    data = dict(enabled=True, active=2, cores=4, loadavg="2.0 1 1.6 3/99 77", meminfo=mem(200),
                mem_psi="some avg10=1.21 avg60=3.9 avg300=4", io_psi="full avg10=1 avg300=2.45",
                disks=[dict(volume=name, total_bytes=123, free_bytes=45) for name in ["state", "projects"]])
    first, report, mac, disabled = replay(
        dict(at_ms=0, supported=True, stat="cpu 40 10 50 90", processes=[proc(1, 9, 800), proc(2, 9, 1000)], **data),
        dict(at_ms=minute, stat="cpu 46 10 54 120", processes=[proc(1, 9, 1100), proc(2, 10, 600), "bad"], **data),
        dict(at_ms=2*minute, platform="macos", **data), dict(at_ms=3*minute, supported=True))
    assert first == dict(load_snapshot=dict(mem_pct=80, cpu_pct=50, running_turns=2, at=epoch))
    assert "load_snapshot" not in report and disabled == {}
    row, = report["performance"]["samples"]
    assert row["scope"] == "host" and row["cpu"] == 25 and row["active"] == 2
    assert row["procs"] == [dict(name="worker+", count=2, cpu=15, mem=14*4096)]
    assert row["mem_total"] == 1024000 and row["mem_used"] == 819200
    assert row["swap_used"] == 17*1024 and row["mem_psi"] == 1.2 and row["io_psi"] == 2.5
    assert len(row["disk"]) == 1 and row["load"] == [2, 1, 1.6]
    other = mac["performance"]["samples"][-1]
    assert "swap_used" not in other and other["load_swap_used"] == 17*1024
    _, current = replay(*[dict(at_ms=i*minute, cgroup=dict(memory_max=8000, memory_current=4000,
        cpu_limit=2, usage_usec=i*60_000_000), **data) for i in range(2)])
    row, = current["performance"]["samples"]
    assert row["memory_scope"] == row["scope"] == "container"
    assert row["mem_used"] == 4000 and row["cpu"] == 50


def retry():
    reports = replay(*[dict(enabled=True, at_ms=i*minute, previous_status=code)
                       for i, code in enumerate([0]*13+[503, 422, 200, 409, 405]+[0]*11)])
    samples = [r.get("performance", {}).get("samples", []) for r in reports]
    assert len(samples[13]) == 10 and samples[13][0]["at"] == epoch+240
    assert all(len(s) == 1 for s in samples[14:17])
    assert not any(samples[17:28]) and len(samples[28]) == 1


def admission():
    rows = replay(*[dict(at_ms=i, meminfo=mem(free), mem_psi=f"some avg10={psi}", platform=system)
                    for i, (free, psi, system) in enumerate([
                        (151, 0, "linux"), (150, 0, "linux"), (173, 0, "linux"), (200, 0, "linux"),
                        (201, 0, "linux"), (700, 10, "linux"), (700, 5, "linux"), (700, 4.99, "linux"),
                        (1, 10, "linux"), (1, 10, "macos")])])
    assert [r.get("held") for r in rows] == [None, 85, 83, 80, None, 30, 30, None, 100, None]


class Hub(Endpoint):
    def reject(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = self.path[8:]
        h = self.server
        h.requests.append((path, data))
        if path == "runners/heartbeat":
            return self.answer(dict(turns_at_once=1, start_places=True, performance=True, features=dict(load_snapshot=True)))
        if path == "jobs/claim" and not h.claimed:
            h.claimed = True
            return self.answer(dict(attempt=dict(id="test", bot="demo", prompt="synthetic", lease_seconds=90,
                config=dict(runtime="pi"), start_reserved=True, start_reservation_seconds=10)))
        if path == "runners/performance" and not h.failed:
            h.failed = True
            return self.reject(503)
        if path == "runners/idle-load" and data["busy"]:
            h.idle.set()
        if path == "attempts/test/start-place":
            if data.get("waiting", "").startswith("computer busy"):
                return self.reject(422)
            return self.answer(dict(reserved="waiting" not in data))
        if path == "attempts/test/events":
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if path == "attempts/test/complete":
            h.done.set()
        return self.answer({})


def supervised(root, hub):
    hub.claimed = hub.failed = False
    hub.requests, hub.idle, hub.done = [], Event(), Event()
    Thread(target=hub.serve_forever, daemon=True).start()
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(PI)
    (root / "append").touch()
    samples = [dict(at_ms=at, ps="67 8192 07:00 worker", meminfo=mem(free), cores=2, loadavg="1 2 3")
               for at, free in [(0, 50), (1_000_000, 300)]]
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", token="synthetic", runner_id="health",
               capacity=1, projects_dir="projects", synthetic_health=dict(epoch=epoch, clock_scale=1800, samples=samples))
    (root / "runner.json").write_text(json.dumps(cfg))
    proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                             "--root", root, "--binary", binary, "run"], stdout=subprocess.DEVNULL)
    try:
        assert hub.done.wait(12) and hub.idle.wait(6), (proc.poll(), [k for k, _ in hub.requests][-12:])
    finally:
        proc.terminate()
        assert proc.wait(timeout=10) == 0

    def bodies(ending):
        return [data for path, data in hub.requests if path.endswith("/"+ending)]

    assert bodies("start-place") == [dict(waiting="computer busy: memory 95%"),
                                     dict(waiting="pre-start requirements"), {}, {}, {}]
    assert bodies("started")[0]["load_snapshot"]["mem_pct"] == 70
    assert bodies("complete")[0]["load_snapshot"]["mem_pct"] == 70
    assert bodies("complete")[0]["outcome"] == "completed"
    assert all("load_snapshot" not in d for d in bodies("claim") + bodies("heartbeat"))
    first, second = bodies("performance")[:2]
    assert second["samples"][:-1] == first["samples"] and len(second["samples"]) == 2
    assert bodies("idle-load")[0]["busy"] == []
    assert bodies("idle-load")[1]["busy"][0]["name"] == "process:worker"


idle()
rates()
retry()
admission()
with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        try:
            supervised(Path(tmp), hub)
        finally:
            hub.shutdown()
print("Idle, Linux rates, performance retry, admission hysteresis, legacy wait and start/completion snapshots passed")
