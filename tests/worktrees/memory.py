"""Check memory pass disposal at the moment the hub sees completion."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint

JOBS = ("failed", "changed", "quiet", "reverse", "retained", "substitute", "disputed")
CLAUDE = r'''
import json, os, pathlib, subprocess, sys
root = pathlib.Path(os.environ["HOME"])
here = pathlib.Path.cwd()
key = here.name.removeprefix("memory-")
assert root.parent == pathlib.Path("/tmp") and root.name.startswith("runner-rattle-")
assert here == root / f".rattle-personal/nightly/ops/memory-{key}"
assert key in ("failed", "changed", "quiet", "reverse", "retained", "substitute", "disputed")
assert json.loads(sys.stdin.readline())["type"] == "user"
def local(*args):
    return subprocess.check_output(["/usr/bin/git", *args], cwd=here,
        timeout=5, text=True, stderr=subprocess.DEVNULL,
        env=dict(PATH="/usr/bin:/bin", HOME=str(root), GIT_CONFIG_GLOBAL="/dev/null",
                 GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                 GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="local@example.invalid",
                 GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="local@example.invalid"))
assert not local("remote")
assert (here/".git").is_dir() and not (here/".git").is_symlink()
base = local("rev-parse", "HEAD")
if key != "quiet":
    (here/"memory").mkdir()
    (here/"memory/note").write_text("private")
    (here/"stray.txt").write_text("loose")
    local("add", "--", "stray.txt" if key == "reverse" else "memory/note")
    local("commit", "-qm", "isolated update")
    assert local("rev-parse", "HEAD") != base
else:
    assert not local("status", "--porcelain")
if key == "retained":
    (here/".rattle-preserve").touch()
elif key == "substitute":
    here.rename(here.with_name("held-substitute"))
    here.mkdir()
    (here/"other").write_text("different")
elif key == "disputed":
    marker = root/"projects/.rattle-worktrees/7-nightly-3-ops-disputed.memory"
    row = json.loads(marker.read_text())
    row["attempt"] = "unknown"
    marker.write_text(json.dumps(row))
(root/("edited-" + key)).touch()
print(json.dumps(dict(type="system", subtype="init", session_id="fixture-" + key)), flush=True)
print(json.dumps(dict(type="result", is_error=key == "failed", result="synthetic turn")), flush=True)
sys.stdin.read()
(root/("exit-" + key)).touch()
'''


def snapshot(hub, key):
    root = hub.root
    base = root / "projects"
    session = "sessions/bot-ops/tidy"
    copy = root / f".rattle-personal/nightly/ops/memory-{key}"
    owner = base / f".rattle-worktrees/7-nightly-3-ops-{key}.memory"
    if not (root / f"edited-{key}").exists():
        return {"edited": False}
    retained = key in ("retained", "substitute", "disputed")
    kept = copy.with_name("held-substitute") if key == "substitute" else copy
    return dict(
        exited=(root / f"exit-{key}").exists(),
        settled=copy.exists() == retained and owner.exists() == retained,
        retained=not retained or ((kept / "stray.txt").is_file() and (kept / "memory/note").is_file()),
        occupant=key != "substitute" or (copy / "other").is_file(),
        owner=key != "disputed" or (owner.is_file() and json.loads(owner.read_text())["attempt"] == "unknown"),
        task=not git(root, session, "status", "--porcelain") and
             git(root, session, "rev-parse", "HEAD") == hub.seed and
             not any((base / session / name).exists() for name in ("memory", "stray.txt")),
        main=not git(root, "bot-ops", "status", "--porcelain") and
             git(root, "bot-ops", "rev-parse", "HEAD") == hub.seed and
             git(root, "comparison.git", "rev-parse", "main") == hub.seed,
        reported=(not any(text.startswith("Nightly memory tidy") for text in hub.notes[key]) if key == "quiet"
                  else any(text.startswith("Nightly memory tidy kept an unverified private checkout" if retained
                           else "Nightly memory tidy: this pass changed") for text in hub.notes[key])),
    )


class Memory(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.index >= len(JOBS) or hub.index != len(hub.done):
                return self.answer({})
            key = JOBS[hub.index]
            hub.index += 1
            return self.answer(dict(attempt=dict(id=key, bot="ops", task=dict(id="tidy"), lane="task:tidy",
                config=dict(runtime="claude", memory_pass=True), prompt="fixture", lease_seconds=90)))
        key = self.path.split("/")[-2]
        if self.path.endswith("/events"):
            for event in body["events"]:
                if event["kind"] == "diagnostic":
                    hub.notes[key].append(event["payload"].get("text", ""))
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.observed[key] = snapshot(hub, key)
            hub.done[key] = body["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Memory) as hub):
        root = hub.root = Path(tmp)
        bot = root / "projects/bot-ops"
        bot.mkdir(parents=True)
        git(root, bot.name, "init", "-q", "-b", "main")
        (bot / "AGENT.md").write_text("Synthetic")
        git(root, bot.name, "add", "--", "AGENT.md")
        git(root, bot.name, "commit", "-qm", "seed")
        hub.seed = git(root, bot.name, "rev-parse", "HEAD")
        git(root, bot.name, "clone", "--bare", "--no-local", "--", ".", "../comparison.git")
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        cfg = dict(projects_dir="projects", runner_id="nightly", token="synthetic", keep_warm=True,
                   repos=dict(ops="projects/bot-ops"), url=f"http://127.0.0.1:{hub.server_port}",
                   synthetic_session_checkouts=True)
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.done, hub.observed, hub.index, hub.finished = {}, {}, 0, threading.Event()
        hub.notes = {key: [] for key in JOBS}
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(35), (runner.poll(), hub.index, hub.done)
            for key in JOBS:
                assert all(hub.observed[key].values()), (key, hub.observed[key])
                assert hub.done[key] == ("failed" if key == "failed" else "completed"), hub.done
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("memory pass exit, discard, retained owners and unchanged Git heads before completion passed")
