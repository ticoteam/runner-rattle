"""Derive device labels from invented samples. No host identifier is read."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
PLAIN = "0123456789abcdef0123456789abcdef"
DASHED = "01234567-89AB-CDEF-0123-456789ABCDEF"
SERIAL = "synthetic-serial"
LISTING = f'''+-o SyntheticExpert <class SyntheticExpert>
    {{
      "IOPlatformSerialNumber" = "{SERIAL}"
      "IOPlatformUUID" = "{DASHED}"
    }}'''
PLIST = f"<plist version=\"1.0\"><dict><key>IOPlatformUUID</key><string>{DASHED}</string></dict></plist>"
REFUSED = dict(error=dict(code="validation", detail="body.device_id: Extra inputs are not permitted"))


def expected(raw):
    return hashlib.sha256(b"tico:device-id:v1\0" + bytes.fromhex(raw)).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value, status=200):
        raw = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.respond([])

    def do_POST(self):
        text = self.rfile.read(int(self.headers["Content-Length"])).decode()
        data = json.loads(text)
        hub = self.server
        hub.bodies.append(text)
        if self.path.endswith("/runners/enroll"):
            hub.enrolled.append(data)
            if hub.legacy and "device_id" in data:
                self.respond(REFUSED, 422)
                return
            # Explicit sizing keeps the later run independent of the worker.
            self.respond(dict(runner_id=data["label"], token="synthetic", operator="fixture",
                              fixture_machine=dict(cpu_count=2, memory_bytes=4 * 2**30)))
        elif self.path.endswith("/runners/heartbeat"):
            hub.beats.append(data.get("device_id"))
            if hub.legacy and "device_id" in data:
                self.respond(REFUSED, 422)
            elif not hub.interrupted:
                hub.interrupted = True
                self.respond({}, 503)
            else:
                self.respond(dict(turns_at_once=0))
                hub.settled.set()
        else:
            self.respond({})


def private(text):
    folded = text.lower().replace("-", "")
    assert PLAIN not in folded and SERIAL.replace("-", "") not in folded
    assert hashlib.sha256(PLAIN.encode()).hexdigest() not in folded


class Fixture:
    def __init__(self, root, hub):
        self.root, self.hub = root, hub
        self.cmd = [sys.executable, supervisor, "--root", root, "--binary", binary]

    def enroll(self, name, code, legacy=False, ok=True):
        """Return the registration and the labels sent while enrolling."""
        self.hub.legacy = legacy
        self.hub.enrolled = []
        (self.root / "code.json").write_text(json.dumps(dict(code="synthetic", **code)))
        result = subprocess.run(
            [*self.cmd, "--config", name + ".json", "enroll", "--code-file", "code.json",
             "--label", name, "--projects", "bots", "--url", f"http://127.0.0.1:{self.hub.server_port}"],
            text=True, capture_output=True, timeout=10)
        private(result.stdout + result.stderr)
        path = self.root / (name + ".json")
        sent = [body.get("device_id") for body in self.hub.enrolled]
        if not ok:
            assert result.returncode == 1 and not sent and not path.exists(), result.returncode
            return None, sent
        assert result.returncode == 0, result.stderr
        private(path.read_text())
        assert path.stat().st_mode & 0o777 == 0o600
        return json.loads(path.read_text()), sent

    def beats(self, name, legacy=False):
        """Run until a heartbeat succeeds after one transient failure."""
        self.hub.legacy, self.hub.interrupted, self.hub.beats = legacy, False, []
        self.hub.settled = threading.Event()
        worker = subprocess.Popen([*self.cmd, "--config", name + ".json", "run"], stdout=subprocess.DEVNULL)
        try:
            assert self.hub.settled.wait(15), self.hub.beats
        finally:
            worker.terminate()
            assert worker.wait(timeout=10) == 0
        return list(self.hub.beats)


def sample(source, text, **fields):
    return dict(synthetic_device=dict(source=source, text=text, **fields))


def identities(fixture):
    label = expected(PLAIN)
    for number, code in enumerate([
            sample("linux", PLAIN), sample("linux", PLAIN.upper() + "\n"), sample("linux", DASHED),
            sample("linux", "{" + DASHED + "}"), sample("linux", "urn:uuid:" + DASHED),
            sample("ioreg", LISTING), sample("linux", PLAIN, kind="linux"),
            sample("ioreg", LISTING, kind="mac")]):
        saved, sent = fixture.enroll(f"same-{number}", code)
        assert sent == [label] and saved["device_id"] == label
    other = "1" + PLAIN[1:]
    saved, sent = fixture.enroll("other", sample("linux", other))
    assert sent == [expected(other)] and saved["device_id"] != label


def unknown(fixture):
    for number, code in enumerate([
            {}, sample("linux", ""), sample("linux", "uninitialized"), sample("linux", "0" * 32),
            sample("linux", "f" * 32), sample("linux", LISTING), sample("ioreg", PLAIN),
            sample("ioreg", f'"IOPlatformSerialNumber" = "{PLAIN}"'),
            sample("ioreg", '"IOPlatformUUID" = ""'), sample("ioreg", PLIST),
            sample("linux", PLAIN, kind="docker")]):
        saved, sent = fixture.enroll(f"unknown-{number}", code)
        assert sent == [None] and "device_id" not in saved
    assert set(fixture.beats("unknown-1")) == {None}


def malformed(fixture):
    for code in [dict(synthetic_device=True), sample("host", PLAIN), sample("linux", None),
                 sample("linux", PLAIN, kind="other"),
                 dict(sample("linux", PLAIN), synthetic_device_id=True)]:
        fixture.enroll("malformed", code, ok=False)


def heartbeats(fixture):
    label = expected(PLAIN)
    # The retry after a transient failure and a restart keep one identity.
    for _ in range(2):
        beats = fixture.beats("same-0")
        assert len(beats) >= 2 and set(beats) == {label}, beats
    # A new enrollment from the other platform sample is the same device.
    assert set(fixture.beats("same-5")) == {label}


def refusal(fixture):
    label = expected(PLAIN)
    saved, sent = fixture.enroll("older", sample("linux", PLAIN), legacy=True)
    assert sent == [label, None]
    # An older hub can learn the retained identity from a later heartbeat.
    assert saved["device_id"] == label
    beats = fixture.beats("older", legacy=True)
    assert beats[0] == label and len(beats) >= 3 and set(beats[1:]) == {None}, beats
    assert set(fixture.beats("older")) == {label}


def explicit(fixture):
    label = "ab" * 32
    saved, sent = fixture.enroll("flag", dict(synthetic_device_id=True))
    assert sent == [label] and saved["device_id"] == label
    saved, sent = fixture.enroll("flag-older", dict(synthetic_device_id=True), legacy=True)
    assert sent == [label, None] and "device_id" not in saved
    saved, sent = fixture.enroll("flag-off", dict(synthetic_device_id=False))
    assert sent == [None] and "device_id" not in saved


with tempfile.TemporaryDirectory(prefix="runner-rattle-device-", dir="/tmp") as folder:
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.bodies = []
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        try:
            fixture = Fixture(Path(folder), hub)
            identities(fixture)
            unknown(fixture)
            malformed(fixture)
            heartbeats(fixture)
            refusal(fixture)
            explicit(fixture)
            private("\n".join(hub.bodies))
        finally:
            hub.shutdown()
            thread.join(timeout=5)
print("Synthetic device samples, salted enrollment, stable heartbeats and refusal passed")
