"""Two live fake processes use separate per-attempt format markers."""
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
label = dict(synthetic=True, runtime="codex", id="sample-plan")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            return self.reply([])
        if self.path.endswith("/credential-runtime"):
            self.server.reads += 1
            return self.reply(dict(subscriptions=[self.server.row]))
        self.reply({})

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            hub.offers.append(body["capabilities"])
            return self.reply(dict(turns_at_once=2))
        if self.path.endswith("/jobs/claim") and hub.queue:
            bot = hub.queue.pop(0)
            return self.reply(dict(attempt=dict(id=bot, bot=bot, prompt=bot, lease_seconds=60,
                subscriptions=[label], config=dict(runtime="codex" if bot == "one" else "claude"),
                fixture_environment=dict(TICO_FIXTURE_CODEX_SLOT="wrong"))))
        if self.path.endswith("/events"):
            return self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/runner-claude-logins"):
            hub.live.extend(body["live"])
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = body
        self.reply({})


child = r"""
from pathlib import Path
import json, os, sys, time

def emit(**data):
    print(json.dumps(data), flush=True)

def request():
    return json.loads(sys.stdin.readline())

root = Path(__file__).resolve().parents[1]
bot = os.environ["HUB_BOT"]
slot = Path(os.environ["TICO_FIXTURE_CODEX_SLOT"])
assert slot.parent == Path("state-marker") and slot.name.startswith("attempt-plan-")
assert "sample-plan" not in str(slot)
folder = root / slot
marker = folder / "fixture-format"
assert folder.stat().st_mode & 0o777 == 0o700 and list(folder.iterdir()) == [marker]
assert marker.stat().st_mode & 0o777 == 0o600 and marker.read_text() == "attempt"
if bot == "one":
    emit(id=request()["id"], result={})
    assert request()["method"] == "initialized"
    emit(id=request()["id"], result=dict(thread=dict(id="base")))
    emit(id=request()["id"], result=dict(turn=dict(id="turn")))
    emit(method="turn/started", params=dict(threadId="base", turn=dict(id="turn")))
else:
    request()
tmp = root / (bot + "-ready")
tmp.write_text(slot.name)
tmp.rename(root / bot)
end = time.monotonic() + 18
while not (root / ("release-" + bot)).exists():
    assert time.monotonic() < end
    time.sleep(.01)
if bot == "one":
    marker.write_text("updated")
    usage = dict(inputTokens=4, cachedInputTokens=1, outputTokens=1, totalTokens=5)
    emit(method="thread/tokenUsage/updated", params=dict(threadId="base", turnId="turn",
         tokenUsage=dict(last=usage, total=usage)))
    emit(method="turn/completed", params=dict(threadId="base", turn=dict(id="turn", status="completed")))
else:
    assert marker.read_text() == "attempt"
    emit(type="result", result="ok", usage=dict(input_tokens=8, output_tokens=2))
sys.stdin.read()
"""


def exercise(root, hub, case):
    positive = case in ("api", "subscription")
    hub.queue = ["one", "two"] if positive else ["one"]
    hub.row = dict(label, kind="codex_login", revision=1, source="attempt",
                   billing=case if positive else "subscription")
    if case == "bad-billing":
        hub.row["billing"] = "unknown"
    if case == "bad-source":
        hub.row["source"] = "unknown"
    hub.offers, hub.live, hub.done, hub.reads = [], [], {}, 0
    cfg = dict(runner_id="marker", url=f"http://127.0.0.1:{hub.server_port}", capacity=2,
               synthetic_plans=True, synthetic_accounts=True, synthetic_attempt_plans=case != "disabled")
    (root / "runner.json").write_text(json.dumps(cfg))
    (root / "fake").mkdir()
    for kind in ("codex", "claude"):
        (root / "fake" / (kind + ".py")).write_text(child)
    worker = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.DEVNULL)
    folder = root / "state-marker"

    def wait(predicate, phase):
        end = time.monotonic() + 14
        while not predicate():
            assert worker.poll() is None and time.monotonic() < end, (case, phase, hub.reads, len(hub.done))
            time.sleep(.025)

    try:
        if positive:
            wait(lambda: (root / "one").exists() and (root / "two").exists(), "concurrent")
            left, right = (folder / (root / bot).read_text() for bot in ["one", "two"])
            assert left != right and left.is_dir() and right.is_dir()
            (root / "release-one").touch()
            wait(lambda: "one" in hub.done and not left.exists(), "first release")
            assert (right / "fixture-format").read_text() == "attempt"
            (root / "release-two").touch()
            wait(lambda: "two" in hub.done and not right.exists(), "second release")
            for bot, billing in [("one", case), ("two", "api")]:
                assert hub.done[bot]["outcome"] == "completed", (case, bot)
                usage = hub.done[bot]["usage"]
                assert usage["billing"] == usage["segments"][0]["billing"] == billing, (case, bot)
            assert "sample-plan" not in json.dumps(hub.done)
        else:
            wait(lambda: bool(hub.done), "refused")
            assert hub.done["one"]["outcome"] == "failed" and not (root / "one").exists()
        assert hub.reads == (2 if positive else 1)
        assert hub.offers and all(("attempt_credentials_v1" in caps) == (case != "disabled") for caps in hub.offers)
        assert not hub.live and not list(folder.glob("attempt-plan-*"))
    finally:
        worker.terminate()
        assert worker.wait(timeout=10) == 0


with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for case in ("api", "subscription", "disabled", "bad-source", "bad-billing"):
            with tempfile.TemporaryDirectory(prefix="runner-rattle-plan-", dir="/tmp") as tmp:
                exercise(Path(tmp), server, case)
    finally:
        server.shutdown()
        thread.join(timeout=5)
print("Per-attempt fixture markers, concurrent release, runtime billing and refusal passed")
