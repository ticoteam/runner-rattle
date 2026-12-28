"""Synthetic warm lease and company skill staging through the loopback supervisor."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Event

ROOT = Path(__file__).resolve().parents[2]
LABELS = ("bare", "lend", "relend", "unlabeled", "denied", "reserved", "stopacp", "single")
CASES = ("warm", "again", "skills", "cached", "link", "none", *LABELS)
FILES = [dict(path="docs/guide.txt", content="fixture guide"), dict(path="SKILL.md", content="# Héllo")]
CANONICAL = json.dumps(sorted(FILES, key=lambda f: f["path"]), sort_keys=True,
                       ensure_ascii=False, separators=(",", ":"))
GOOD = hashlib.sha256(CANONICAL.encode()).hexdigest()
BAD = "0" * 64
BUNDLE = dict(name="sample", sha256=GOOD)
CLAUDE = r'''
import os, sys, json
from pathlib import Path

folder = Path(__file__).parent
def record(name):
    with (folder / "labels").open("a") as file:
        print(name, file=file)

def emit(**fields):
    print(json.dumps(fields), flush=True)

assert "HUB_TOKEN" not in os.environ
record("launch")
for line in sys.stdin:
    req = json.loads(line)
    name = req["message"]["content"][0]["text"]
    option = "--resume" if name in ("lend", "relend", "unlabeled") else "--session-id"
    sid = sys.argv[sys.argv.index(option) + 1]
    if name != "single":
        assert sid == "lease-claude"
    if name in ("lend", "relend", "single"):
        path = Path(os.environ["TICO_LEASE_FILE"])
        assert path.read_text() == "fixture-" + name
        assert not path.stat().st_mode & 0o077
    else:
        assert "TICO_LEASE_FILE" not in os.environ
    record(name)
    emit(type="system", subtype="init", session_id=sid)
    emit(type="user", isReplay=True, uuid=req["uuid"])
    emit(type="result", result=name)
    if name == "single":
        assert not sys.stdin.readline()
        if not path.read_text():
            record("released")
        break
'''
ACP = r'''
import json, os, signal, sys
from pathlib import Path

folder = Path(__file__).parent
if os.environ.get("TICO_FIXTURE_CASE") != "stopacp":
    (folder / "unexpected").touch()
    sys.exit(1)

label = Path(os.environ["TICO_LEASE_FILE"])
assert label.read_text() == "fixture-stopacp"

def stopping(*_):
    if label.read_text() == "":
        (folder / "acp-revoked").touch()
    os._exit(0)

signal.signal(signal.SIGTERM, stopping)
def read(method):
    req = json.loads(sys.stdin.readline())
    assert req["method"] == method
    return req["id"]

def send(**row):
    print(json.dumps(row), flush=True)

send(id=read("initialize"), result={})
send(id=read("authenticate"), result={})
send(id=read("session/new"), result=dict(sessionId="fixture-acp"))
prompt = read("session/prompt")
send(method="session/update", params=dict(sessionId="fixture-acp", update=dict(
     sessionUpdate="agent_message_chunk", content=dict(type="text", text="stopacp"))))
send(id=prompt, result=dict(stopReason="end_turn"))
while True:
    signal.pause()
'''


FAKE = r'''
import os, sys, json
from pathlib import Path
assert os.environ["HUB_BOT"] == "agent"
assert os.environ["TICO_FIXTURE_COLOR"] == "blue"
assert "TICO_FIXTURE_FORBIDDEN" not in os.environ
assert "HUB_TOKEN" not in os.environ
assert os.environ.get("PATH") != "replaced"
count = 0
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "prompt":
        continue
    case = req["message"]
    count += 1
    if case in ("warm", "again"):
        assert count == (1 if case == "warm" else 2)
        path = Path(os.environ["TICO_LEASE_FILE"])
        assert not path.stat().st_mode & 0o077
        assert path.read_text() == "fixture-" + case
    else:
        assert "TICO_LEASE_FILE" not in os.environ
    if case in ("skills", "cached"):
        staged = Path(os.environ["TICO_SKILLS_DIR"])
        skills = staged / ".claude/skills"
        assert (skills / "sample/SKILL.md").read_text() == "# Héllo"
        assert (skills / "sample/docs/guide.txt").read_text() == "fixture guide"
        assert not (skills / "bad").exists()
        assert str(skills).endswith(sys.argv[sys.argv.index("--skill") + 1])
        assert json.loads((staged / ".agents/skills.json").read_text())["entries"][0]["path"] == ".claude/skills"
    else:
        assert "TICO_SKILLS_DIR" not in os.environ and "--skill" not in sys.argv
    for event in [dict(type="session", id="material"), dict(type="message_end",
                  message=dict(role="assistant", content=case)), dict(type="agent_settled")]:
        print(json.dumps(event), flush=True)
'''


def check(test, label):
    if not test:
        raise AssertionError(label)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.removeprefix("/api/v2/")
        if path == "attempts/none/skills":
            self.reply({}, 404)
        elif path.endswith("/skills"):
            self.reply(dict(skills=[BUNDLE, BUNDLE, dict(name="bad", sha256=BAD),
                                   dict(name="../escape", sha256=GOOD)]))
        elif path.startswith("skills/bundles/"):
            if path.endswith(GOOD):
                self.server.fetches += 1
            self.reply(dict(files=FILES))
        else:
            self.reply([])

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        body = json.loads(raw)
        path = self.path.removeprefix("/api/v2/")
        hub = self.server
        if path == "jobs/claim":
            if hub.index == len(CASES) or len(hub.done) != hub.index:
                self.reply({})
                return
            case = CASES[hub.index]
            hub.index += 1
            if case in LABELS:
                attempt = dict(id=case, bot="actor", config=dict(runtime="claude"),
                               synthetic_lease=case not in ("bare", "unlabeled"),
                               thread_id="lease-claude", prompt=case, lease_seconds=90,
                               run_timings=True, run_timings_turn=True)
                if case == "single":
                    attempt["bot"] = "one"
                    del attempt["thread_id"]
                if case == "stopacp":
                    attempt.update(bot="stopacp", config=dict(runtime="antigravity"),
                                   fixture_environment=dict(TICO_FIXTURE_CASE=case))
                    del attempt["thread_id"]
                if case in ("denied", "reserved"):
                    attempt.update(bot="other", config=dict(runtime="antigravity"))
                    occupied = hub.root / "state-material/warm" / ("turn-" + case)
                    if case == "denied":
                        occupied = occupied / "lease-token"
                    occupied.mkdir(parents=True)
                    (occupied / ("control" if case == "denied" else "lease-pending")).write_text("occupied")
                return self.reply(dict(attempt=attempt))
            if case == "link":
                entry = next((hub.root / "state-material/skill-sessions").glob("*/.claude/skills/sample/SKILL.md"), None)
                if entry:
                    entry.unlink()
                    entry.symlink_to(hub.root / "untouched")
                    hub.linked = True
            warm = case in ("warm", "again")
            env = dict(TICO_FIXTURE_COLOR="blue", PATH="replaced", TICO_FIXTURE_FORBIDDEN="bad input")
            self.reply(dict(attempt=dict(id=case, bot="agent", config=dict(runtime="pi"),
                prompt=case, thread_id="material", synthetic_lease=warm, company_skills=not warm,
                fixture_environment=env, lease_seconds=90)))
        elif path.endswith("/skills/receipt"):
            aid = path.split("/")[1]
            key = "skills-receipt:" + aid + ":" + hashlib.sha256(raw).hexdigest()[:16]
            if self.headers.get("Idempotency-Key") != key or body != dict(staged=[BUNDLE]):
                hub.errors.append("receipt content")
            hub.receipts.append(aid)
            self.reply({})
        elif path.endswith("/started"):
            aid = path.split("/")[1]
            if aid in ("denied", "reserved"):
                hub.errors.append("accepted blocked launch")
            if aid in ("skills", "cached") and aid not in hub.receipts:
                hub.errors.append("missing receipt")
            self.reply({})
        elif path.endswith("/events"):
            self.reply(dict(ack_seq=body["events"][-1]["seq"]))
        elif path.endswith("/complete"):
            aid = path.split("/")[1]
            if aid in ("warm", "again"):
                lease = hub.root / "state-material/warm/turn-warm/lease-token"
                if not lease.exists() or lease.read_text() != "":
                    hub.errors.append("retained lease")
            if aid in ("lend", "relend", "single"):
                first = "single" if aid == "single" else "lend"
                label = hub.root / f"state-material/warm/turn-{first}/lease-token"
                if not label.is_file() or label.read_text():
                    hub.errors.append("retained Claude label")
            hub.done[aid] = body
            self.reply({})
            if len(hub.done) == len(CASES):
                hub.finished.set()
        elif path.endswith("/heartbeat"):
            self.reply(dict(turns_at_once=1))
        else:
            self.reply({})


def run(root, binary, server):
    (root / "fake").mkdir()
    (root / "fake/pi.py").write_text(FAKE)
    (root / "fake/claude.py").write_text(CLAUDE)
    (root / "fake/antigravity.py").write_text(ACP)
    (root / "untouched").write_text("control")
    cfg = dict(url=f"http://127.0.0.1:{server.server_port}", runner_id="material",
               token="synthetic", projects_dir="projects", keep_warm=True, capacity=1)
    (root / "runner.json").write_text(json.dumps(cfg))
    runner = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        check(server.finished.wait(45), f"material check blocked after {len(server.done)} jobs")
        runner.terminate()
        runner.wait(timeout=10)
        check(runner.returncode == 0, "material stop")
    finally:
        if runner.poll() is None:
            runner.terminate()
            try:
                runner.wait(timeout=5)
            except subprocess.TimeoutExpired:
                runner.kill()
                runner.wait()
    for case in CASES:
        row = server.done[case]
        if case in ("denied", "reserved"):
            check(row["outcome"] == "failed" and not (root / "fake/unexpected").exists(), "unwritable fixture label")
            folder = root / "state-material/warm" / ("turn-" + case)
            if case == "denied":
                check((folder / "lease-token/control").read_text() == "occupied", "occupied label retained")
                check(not (folder / "lease-pending").exists(), "failed write left a temporary label")
            else:
                check((folder / "lease-pending").read_text() == "occupied", "unowned temporary label retained")
                check(not (folder / "lease-token").exists(), "blocked label published")
            print("PASS material", case)
            continue
        check(row["outcome"] == "completed" and row["text"] == case, "material " + case)
        if case in LABELS:
            check(row["timings"]["warm"] == (case == "relend"), "label reuse " + case)
        print("PASS material", case)
    check((root / "fake/labels").read_text().splitlines() == [
          "launch", "bare", "launch", "lend", "relend", "launch", "unlabeled", "launch", "single", "released"],
          "one process per lease mode, blank on close")
    check(server.fetches == 1, "skill cache missed")
    check((root / "fake/acp-revoked").is_file(), "ACP must lose its fixture label before TERM")
    check(server.receipts == ["skills", "cached"] and not server.errors, "skill receipt or lease")
    check(server.linked and (root / "untouched").read_text() == "control", "link isolation")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as hub:
        hub.index, hub.fetches, hub.linked = 0, 0, False
        hub.receipts, hub.done, hub.errors = [], {}, []
        hub.finished, hub.root = Event(), Path(tmp)
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            run(hub.root, Path(sys.argv[1]).resolve(), hub)
        finally:
            hub.shutdown()
