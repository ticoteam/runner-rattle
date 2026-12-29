"""Exercise startup after killing only the owned synthetic runner."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
tests = Path(__file__).resolve().parents[1]
supervisor = tests.parent / "supervisor.py"
crash = runpy.run_path(str(tests / "restart.py"))["crash"]


def claim(case):
    kind = "antigravity" if case == "acp" else "codex"
    row = dict(id="fixture-" + case, kind=kind + "_login", runtime=kind, synthetic=True, revision=1)
    label = dict(row, billing="subscription")
    if kind == "antigravity":
        label["encoding"] = "legacy"
    return dict(id=case, bot=case, prompt="slot", lease_seconds=60, config=dict(runtime=kind),
                subscriptions=[dict(row, source="agent")], attempt_credential_required=True,
                attempt_credential=label, fixture_environment=dict(TICO_FIXTURE_CASE=case))


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply([] if self.path.endswith("/assignments") else {})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        if self.path.endswith("/jobs/claim") and hub.queue:
            return self.reply(dict(attempt=claim(hub.queue.pop(0))))
        if self.path.endswith("/runners/heartbeat"):
            hub.beat.set()
        if self.path.endswith("/events"):
            return self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        self.reply({})


child = r"""
from pathlib import Path
import os, sys
case = os.environ["TICO_FIXTURE_CASE"]
path = (Path(sys.argv[sys.argv.index("--gemini-dir") + 1]) if case == "acp"
        else Path(os.environ["TICO_FIXTURE_CODEX_SLOT"]))
assert path.parent == Path("state-sweep")
ready = Path(__file__).parent / case
tmp = ready.with_suffix(".writing")
tmp.write_text(path.name)
tmp.rename(ready)
sys.stdin.read()
"""


def exercise(root, hub):
    fake = root / "fake"
    fake.mkdir()
    for rt in ("antigravity", "codex"):
        (fake / (rt + ".py")).write_text(child)
    cases = ["acp", "intact", "mutated", "replaced", "external", "hard"]
    hub.queue, hub.beat = cases.copy(), threading.Event()
    settings = dict(runner_id="sweep", capacity=len(cases), url=f"http://127.0.0.1:{hub.server_port}",
                    synthetic_accounts=True, synthetic_plans=True, synthetic_attempt_plans=True)
    (root / "runner.json").write_text(json.dumps(settings))
    command = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    base = root / "state-sweep"
    try:
        end = time.monotonic() + 20
        while not all((fake / case).is_file() for case in cases):
            assert proc.poll() is None and time.monotonic() < end, ("unsettled synthetic slots", len(hub.queue))
            time.sleep(.02)
        folders = {case: base / (fake / case).read_text() for case in cases}
        assert len(set(folders.values())) == len(cases)
        for case, folder in folders.items():
            saved = base / (".rattle-slot-" + folder.name)
            assert saved.is_file() and saved.stat().st_mode & 0o777 == 0o600
            assert (folder / "fixture-format").read_text() == ("legacy" if case == "acp" else "attempt")
        crash(proc, binary)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    assert all(p.is_dir() for p in folders.values())
    (folders["mutated"] / "fixture-format").write_text("changed")
    marker = folders["replaced"] / "fixture-format"
    marker.rename(base / "original")
    marker.write_text("attempt")
    marker.chmod(0o600)
    marker = folders["external"] / "fixture-format"
    marker.unlink()
    marker.symlink_to(base / "original")
    os.link(folders["hard"] / "fixture-format", base / "alias")
    foreign = base / "attempt-plan-00000000-0000-4000-8000-000000000000"
    foreign.mkdir(mode=0o700)
    (foreign / "fixture-format").write_text("attempt")
    (foreign / "fixture-format").chmod(0o600)
    hub.beat.clear()
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    try:
        assert hub.beat.wait(20)
        for case in ("intact", "acp"):
            assert not folders[case].exists()
            assert not (base / (".rattle-slot-" + folders[case].name)).exists()
        assert (folders["external"] / "fixture-format").is_symlink()
        assert (base / "original").read_text() == "attempt"
        assert (folders["hard"] / "fixture-format").samefile(base / "alias")
        assert (folders["mutated"] / "fixture-format").read_text() == "changed"
        assert (folders["replaced"] / "fixture-format").read_text() == "attempt"
        assert (foreign / "fixture-format").read_text() == "attempt"
    finally:
        proc.terminate()
        assert proc.wait(timeout=10) == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-slots-", dir="/tmp") as tmp:
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(Path(tmp), hub)
        finally:
            hub.shutdown()
            thread.join(timeout=5)
print("Private marker cleanup recovered a killed synthetic runner and preserved replacements")
