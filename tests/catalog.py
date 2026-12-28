"""Exercise synthetic template assignment, refresh and local edit retention."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
from restart import Endpoint

assert __debug__
binary = Path(sys.argv[1]).resolve()
adapter = Path(__file__).resolve().parents[1] / "supervisor.py"


def assigned(bot, name="", generation=1, runner="fixture", **options):
    return dict(bot=bot, runner_id=runner, state="active", generation=generation,
                config=dict(runtime="claude", template=name, **options))


assignments = [
    assigned("botops"), assigned("sales", "special"), assigned("ops"), assigned("known", "special"),
    assigned("transferred", "special", 2), assigned("outside", "special", runner="another"),
    assigned("shared", "special", shared_from="sales"), assigned("malformed", "bad"),
]


class Hub(Endpoint):
    def do_GET(self):
        self.answer(assignments if self.path.endswith("/assignments") else [])

    def do_POST(self):
        h = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/heartbeat"):
            h.readiness = body["readiness"]["bots"]
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim") and h.pending:
            name = h.pending.pop(0)
            return self.answer(dict(attempt=dict(id=name, bot="sales", prompt="read " + name,
                lease_seconds=90, config=dict(runtime="claude"))))
        if self.path.endswith("/template/refresh"):
            h.reports.append((self.path, body))
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            h.results.append(body["outcome"])
            self.answer({})
            if len(h.results) == h.expected:
                h.done.set()
            return
        self.answer({})


def checkout(root, server):
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text("""
import json, sys
from pathlib import Path
for line in sys.stdin:
    if json.loads(line)['type'] == 'user':
        expected = 'old' if 'read first' in line else 'new'
        assert Path('AGENTS.md').read_text() == expected
        print(json.dumps(dict(type='result', result='ok', is_error=False)), flush=True)
        break
""")
    repos = {r["bot"]:"repository-fixture/sources/catalog-"+r["bot"] for r in assignments}
    cards = {"special":{"AGENTS.md":"old","local.md":"seed","obsolete.md":"remove"},
             "agent-ops":{"AGENTS.md":"builtin"}, "bad":{"../escape":"refused","AGENTS.md":"bad"}}
    cfg = dict(runner_id="fixture", projects_dir="projects", url=f"http://127.0.0.1:{server.server_port}",
               repos=repos, synthetic_catalog=dict(cards=cards, history=dict(known="present")))
    Thread(target=server.serve_forever, daemon=True).start()

    def run(*turns):
        server.expected = len(turns)
        server.pending, server.results, server.reports = list(turns), [], []
        server.done = Event()
        (root / "runner.json").write_text(json.dumps(cfg))
        proc = subprocess.Popen([sys.executable, adapter, "--root", root, "--binary", binary, "run"],
                                stdout=subprocess.DEVNULL)
        try:
            assert server.done.wait(15), (proc.poll(), server.pending, server.results)
            assert server.results == ["completed"] * len(turns), server.results
        finally:
            proc.terminate()
            assert proc.wait(timeout=10) == 0

    repo = root / repos["sales"]

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True,
            env=dict(HOME=str(root), PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1",
                     GIT_CONFIG_GLOBAL="/dev/null", GIT_ALLOW_PROTOCOL="file"), timeout=5).strip()

    try:
        run("first")
        assert server.readiness["sales"]["repository_present"] and not server.reports
        assert (root / repos["botops"] / "AGENTS.md").read_text() == "builtin"
        assert all(not (root / path).exists() for key, path in repos.items() if key not in ("sales","botops"))
        assert "Catalog setup" in server.readiness["malformed"]["problems"][0]
        assert git("rev-list", "--count", "HEAD") == "1"
        (repo / "local.md").write_text("edited")
        cards["special"] = {"AGENTS.md":"new", "local.md":"template", "added.md":"added"}
        run("second", "third")
        assert len(server.reports) == 1 and server.reports[0][0] == "/api/v2/bots/sales/template/refresh"
        assert server.reports[0][1] == dict(template="special", to_version="", kept=["local.md"],
            added=["added.md"], updated=["AGENTS.md"], removed=["obsolete.md"])
        assert (repo / "local.md").read_text() == "edited"
        assert not (repo / "obsolete.md").exists()
        assert git("rev-list", "--count", "HEAD") == "2"
        assert git("show", "HEAD:local.md") == "seed"
        assert git("show", "HEAD:AGENTS.md") == "new" and git("show", "HEAD:added.md") == "added"
        del cards["special"]
        run("fourth")
        assert server.reports == [("/api/v2/bots/sales/template/refresh",dict(template="special", missing=True))]
    finally:
        server.shutdown()
    print("Catalog initialized two local repositories and refreshed before launch. Local edits retained across 503")


with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
        ThreadingHTTPServer(("127.0.0.1",0),Hub) as server:
    checkout(Path(tmp), server)
