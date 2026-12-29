"""Refresh staged company skills on a generated Codex worker."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

ROOT = Path(__file__).resolve().parents[2]
CASES = dict(first="A", same="A", changed="B", refused="C", restored="B", empty=None,
             enabled="A", blocked=None, unsupported="C", retried="C")
FILES = {key: [dict(path="SKILL.md", content=key)] for key in "ABC"}
DIGEST = {key: hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
          for key, body in FILES.items()}

CHILD = r'''
import json, os, sys
from pathlib import Path

folder = Path(__file__).parent
assert "TICO_SKILLS_DIR" not in os.environ
active = "-"

def record(*values):
    with (folder / "actions").open("a") as log:
        print(*values, file=log)

def send(**row):
    print(json.dumps(row), flush=True)

for line in sys.stdin:
    row = json.loads(line)
    op = row["method"]
    case = (folder / "turn").read_text()
    if op == "initialize":
        record("launch")
        send(id=row["id"], result={})
    elif op == "initialized":
        continue
    elif op == "skills/extraRoots/set":
        roots = row["params"]["extraRoots"]
        assert len(roots) <= 1
        if roots:
            directory = Path(roots[0])
            assert directory.parts[-2:] == (".claude", "skills")
            assert directory.resolve().is_relative_to((folder.parent / "state-roots" / "skill-sessions").resolve())
            want = (directory / "demo" / "SKILL.md").read_text()
            assert want in ("A", "B", "C")
        else:
            want = "-"
        record(case, "set", want)
        if case in ("blocked", "unsupported") or case == "refused" and want != "-":
            send(id=row["id"], error=dict(message="disabled by fixture"))
        else:
            active = want
            send(id=row["id"], result={})
    elif op in ("thread/start", "thread/resume"):
        if op == "thread/resume":
            assert row["params"]["threadId"] == "shared"
        record(op)
        send(id=row["id"], result=dict(thread=dict(id="shared")))
    elif op == "turn/start":
        assert row["params"]["input"][0]["text"] == case
        record(case, "prompt", active)
        send(id=row["id"], result=dict(turn=dict(id=case)))
        send(method="turn/started", params=dict(threadId="shared", turn=dict(id=case)))
        send(method="turn/completed", params=dict(threadId="shared", turn=dict(id=case, status="completed")))
    else:
        raise AssertionError("unexpected method")
'''


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, rows=None, **body):
        raw = json.dumps(body if rows is None else rows).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.endswith("/assignments"):
            return self.reply([])
        if self.path.endswith("/skills"):
            key = CASES[self.path.split("/")[-2]]
            return self.reply(skills=[dict(name="demo", sha256=DIGEST[key])])
        if "/skills/bundles/" in self.path:
            digest = self.path.split("/")[-1]
            key, = [k for k, value in DIGEST.items() if digest == value]
            self.server.fetched.append(key)
            return self.reply(files=FILES[key])
        self.reply()

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        aid, op = self.path.split("/")[-2:]
        if op == "claim" and len(hub.done) == hub.n and hub.n < len(CASES):
            case = list(CASES)[hub.n]
            hub.n += 1
            (hub.folder / "turn").write_text(case)
            return self.reply(attempt=dict(id=case, thread_id="shared", bot="demo", config=dict(runtime="codex"),
                              prompt=case, lease_seconds=90, company_skills=bool(CASES[case]),
                              run_timings=True, run_timings_turn=True))
        if op == "heartbeat":
            return self.reply(turns_at_once=1)
        if op == "receipt":
            owner = self.path.split("/")[-3]
            hub.receipts.append((owner, body))
        if op == "events":
            return self.reply(ack_seq=body["events"][-1]["seq"])
        if op == "complete":
            hub.done[aid] = body
        self.reply()
        if len(hub.done) == len(CASES):
            hub.end.set()


def run(binary):
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Hub) as hub:
        root = Path(tmp)
        hub.n, hub.done, hub.end = 0, {}, Event()
        hub.fetched, hub.receipts, hub.folder = [], [], root / "fake"
        hub.folder.mkdir()
        (hub.folder / "codex.py").write_text(CHILD)
        cfg = dict(runner_id="roots", projects_dir="projects", url=f"http://127.0.0.1:{hub.server_port}",
                   keep_warm=True, capacity=1)
        (root / "runner.json").write_text(json.dumps(cfg))
        Thread(target=hub.serve_forever, daemon=True).start()
        child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root,
                                  "--binary", binary, "run"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert hub.end.wait(40), ("skill refresh", hub.n, len(hub.done))
        finally:
            child.terminate()
            try:
                assert child.wait(timeout=10) == 0
            finally:
                hub.shutdown()
        assert hub.fetched == ["A", "B", "C"]
        assert hub.receipts == [(case, dict(staged=[dict(name="demo", sha256=DIGEST[key])]))
                                for case, key in CASES.items() if key]
        for case, row in hub.done.items():
            assert row["outcome"] == ("failed" if case == "blocked" else "completed"), case
            assert row["timings"]["warm"] == (case not in ("first", "unsupported")), case
        assert (hub.folder / "actions").read_text().splitlines() == [
            "launch", "first set A", "thread/start", "first prompt A", "same prompt A",
            "changed set B", "changed prompt B", "refused set C", "refused set -", "refused prompt -",
            "restored set B", "restored prompt B", "empty set -", "empty prompt -",
            "enabled set A", "enabled prompt A", "blocked set -", "launch", "unsupported set C",
            "thread/resume", "unsupported prompt -", "retried set C", "retried prompt C"]
        print("PASS Codex changed, unchanged, removed, unsupported and refused company roots")


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
