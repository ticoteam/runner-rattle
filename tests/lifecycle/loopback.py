"""Use only a fake updater and generated marks. A restart must reload its claim fence."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
current = "0.3.46"
desired = "0.3.47"


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status=200, value=None):
        payload = json.dumps({} if value is None else value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        hub = self.server
        if self.path == "/api/v2/runners/assignments":
            self.reply(value=[])
        elif self.path == f"/api/v2/runners/desired?kind={hub.kind}":
            self.reply(value=dict(version=hub.version, features=dict(hub.features)))
        elif self.path == "/status":
            hub.asked += 1
            if hub.hold_first and hub.asked == 1:
                # A slow comparison with main. Other requests keep moving.
                hub.release.wait(9)
            verdict = hub.verdict
            hub.answers.append(verdict)
            if verdict is None:
                self.reply(503)
            else:
                self.reply(value=verdict)
        else:
            self.reply(404)

    def do_POST(self):
        hub = self.server
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v2/runners/heartbeat":
            hub.beats.append(message)
            # A refused report is sent again after a second instead of
            # fifteen. Accept one on request so claims can open.
            refuse = hub.fast and not hub.accept
            hub.accept = False
            self.reply(503 if refuse else 200)
        elif self.path == "/api/v2/jobs/claim":
            hub.claims.append(message)
            self.reply(value={"attempt": None})
        elif self.path == "/update":
            hub.updates.append(message)
            if hub.kind == "docker":
                hub.verdict = dict(state="restarting", to=desired)
                self.reply(409)
            else:
                self.reply(500)
        else:
            self.reply(404)


def wait(condition, seconds=12):
    until = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < until, "synthetic update endpoint timed out"
        time.sleep(0.02)


@contextmanager
def run(root):
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        yield
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert child.returncode == 0


def prepare(hub, root, kind, **extra):
    url = f"http://127.0.0.1:{hub.server_port}"
    hub.kind = kind
    hub.verdict = dict(state="healthy", to=current)
    hub.updates, hub.claims, hub.beats, hub.answers = [], [], [], []
    hub.version, hub.features = desired, dict(runner_drain=True)
    hub.asked, hub.hold_first, hub.fast, hub.accept = 0, False, False, False
    hub.release = threading.Event()
    config = dict(url=url, runner_id="sim", projects_dir="bots",
                  kind="docker" if kind == "docker" else "checkout",
                  release=current, synthetic_updates=True, updater_url=url, update_poll_ms=100, **extra)
    (root / "runner.json").write_text(json.dumps(config))
    (root / "bots").mkdir()
    return root / "state-sim"


def exercise(hub, root, kind):
    state = prepare(hub, root, kind)
    if kind == "docker":
        hold = state / "docker-update-hold.json"
        with run(root):
            wait(hold.is_file)
            assert json.loads(hold.read_text())["to"] == desired
            assert not hub.claims
        hub.verdict = None
        with run(root):
            wait(lambda: hub.answers.count(None) >= 2)
            assert hold.is_file() and not hub.claims
            wrong = dict(state="healthy", to="0.3.45")
            hub.verdict = wrong
            wait(lambda: hub.answers.count(wrong) >= 2)
            assert hold.is_file() and not hub.claims
            hub.verdict = dict(state="failed", to=desired)
            wait(lambda: hub.claims)
            assert not hold.exists()
        hold.write_text("unreadable")
        hub.claims.clear()
        hub.answers.clear()
        with run(root):
            wait(lambda: len(hub.answers) >= 2)
            assert not hub.claims
            hold.unlink()
            wait(lambda: hub.claims)
    else:
        status = state / "update-status.json"
        with run(root):
            wait(lambda: status.is_file() and hub.claims)
            saved = json.loads(status.read_text())
            assert saved["cause"] == "launcher" and saved["target"] == desired
            assert "the updater answered 500" in saved["error"]
        previous = len(hub.claims)
        with run(root):
            wait(lambda: len(hub.claims) > previous)
    assert hub.updates == [{"version": desired}]
    assert len(hub.beats) >= 2


def fresh(hub, seconds=12):
    """Skip a report that may have been composed before the last change."""
    count = len(hub.beats)
    wait(lambda: len(hub.beats) >= count + 2, seconds)
    return hub.beats[-1]


def main_check(hub, root):
    prepare(hub, root, "linux", checkout_poll_ms=100)
    head, running = "a" * 40, "b" * 40
    position = dict(head=head, running=running, ahead=0, behind=2, note="the checkout has changed files")
    hub.version, hub.hold_first, hub.fast = "", True, True
    hub.verdict = dict(state="healthy", to=current, checkout=position)
    with run(root):
        try:
            wait(lambda: hub.asked == 1)
            # Neither the first claim nor any heartbeat waits for the check,
            # and later passes do not start another one beside it.
            wait(lambda: len(hub.beats) >= 2)
            hub.accept = True
            wait(lambda: hub.claims, 4)
            assert hub.asked == 1 and not hub.answers
            assert all("checkout" not in beat for beat in hub.beats)
            # A release named meanwhile waits until the checkout is free.
            hub.version = desired
            wait(lambda: len(hub.answers) >= 3, 5)
            assert not hub.updates and not hub.release.is_set()
        finally:
            hub.release.set()
        wait(lambda: hub.updates)
        # The accepted report also spaces the next one normally.
        assert "checkout" not in fresh(hub, 25)
        hub.version = ""
        wait(lambda: "checkout" in hub.beats[-1])
        seen = hub.beats[-1]
        checkout = dict(seen["checkout"])
        assert checkout.pop("checked_at").endswith("Z")
        assert checkout == dict(head=head, running=running, ahead=0, behind=2, blocked=position["note"])
        assert seen["update"]["state"] == "idle" and seen["release"] == current
        # A comparison that cannot be read is unknown, never up to date.
        hub.verdict = dict(state="healthy", to=current, checkout=dict(head=head, behind=0))
        assert "checkout" not in fresh(hub)
    assert hub.updates == [{"version": desired}]


def safety_reports(hub, root):
    revision = "c" * 40
    state = prepare(hub, root, "linux", commit=revision)
    marks = state / "entry-marks"
    marks.mkdir(parents=True)
    boot, unit = marks / "boot-entry", marks / "tico-cloud-machine.service"
    launch = "[Service]\nExecStart=/fixture/python -m {}.cloud_machine boot\n"
    saved = "the checkout is on branch demo/fix; switch it to main to follow releases"
    clean = dict(branch="demo/fix", changed=[], operation="")
    hub.fast = True

    def report(recovery, *notes):
        hub.verdict = dict(state="blocked", target=desired, error=saved, recovery=recovery)
        beat = fresh(hub)
        assert beat["update"]["state"] == "blocked" and beat["update"]["target"] == desired
        assert all(note in beat["update"]["error"] for note in notes), beat["update"]
        return beat

    hub.verdict = dict(state="blocked", target=desired, error=saved)
    with run(root):
        wait(lambda: hub.beats)
        # Neither field is sent to a server that did not ask for it.
        beat = report(clean, "demo/fix", "automatically")
        assert "entry" not in beat and "commit" not in beat
        hub.features = dict(runner_drain=True, runner_entry=True, runner_commit=True)
        beat = report(dict(clean, changed=["app.py"]), "cannot recover", "app.py")
        assert beat["entry"] == "runner_support" and beat["commit"] == revision
        # A generated cloud marker makes both boot records necessary.
        (marks / "cloud-machine.json").write_text("{}")
        boot.write_text("runner_support\n")
        assert "entry" not in report(dict(clean, operation="merge"), "cannot recover", "merge in progress")
        unit.write_text(launch.format("runner_support"))
        assert report(None, saved)["entry"] == "runner_support"
        boot.write_text("")
        assert "entry" not in report(clean, "automatically")
        unit.write_text(launch.format("runner"))
        assert report(clean, "automatically")["entry"] == "runner"
        hub.features = dict(runner_drain=True)
        beat = fresh(hub)
        assert "entry" not in beat and "commit" not in beat
        # The refusal explains itself without holding new work.
        assert not hub.claims
        hub.accept = True
        wait(lambda: hub.claims)
    assert not hub.updates


with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as hub:
    server_thread = threading.Thread(target=hub.serve_forever, daemon=True)
    server_thread.start()
    try:
        for kind in ("docker", "linux"):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-update-", dir="/tmp") as tmp:
                exercise(hub, Path(tmp), kind)
        for case in (main_check, safety_reports):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-update-", dir="/tmp") as tmp:
                case(hub, Path(tmp))
    finally:
        hub.shutdown()
        server_thread.join(timeout=5)
print("Loopback main check, branch recovery notes and starting package reports passed")
print("Loopback update hold, restart, target matching and launcher backoff passed")
