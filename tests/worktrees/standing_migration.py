"""Older template instructions migrated by managed turns in disposable repositories."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint

# Attempt, repository. A second attempt on one repository must change nothing.
MOVED = [("pointer", "pointer"), ("extra", "extra"), ("past", "past"), ("past-again", "past"),
         ("steps", "steps"), ("steps-again", "steps"), ("section", "section"),
         ("section-again", "section"), ("links", "links"), ("links-again", "links"),
         ("resumed", "resumed")]
REFUSED = ["elsewhere", "untracked", "owner", "staged", "edited"]
JOBS = MOVED + [(key, key) for key in REFUSED]
COMMIT = "Instructions: AGENTS.md with Tico's standing section"
OPEN = ("<!-- tico:standing (Tico keeps this section the same for every bot and rewrites it; "
        "put your own instructions above it) -->")
CLOSE = "<!-- /tico:standing -->"
POINTER = "Read AGENT.md for this fixture's instructions.\n"
OLD = """# Fixture

If `state.md` says setup has not finished, begin here:
1. Record each answer in `state.md` with its date.

1. Read `state.md`, then the synthetic task.
2. Rewrite `state.md`, then save
   the decision.

Own line: compare state.md with the paper copy.
Own line: Read `state.md` android notes.
"""
NEW = """# Fixture

If setup has not finished (Tico marks you Needs setup), begin here:
1. Record each answer in `knowledge/` with its date.

1. Read the synthetic task.
2. Note progress on the task, then save
   the decision.

Own line: compare state.md with the paper copy.
Own line: Read `state.md` android notes.
"""
CHILD = r'''
from pathlib import Path
import json, os, sys
assert json.loads(sys.stdin.readline())["type"] == "user"
base = Path.cwd()
assert not (base / "AGENTS.md").is_symlink()
with (Path(os.environ["HOME"]) / "seen").open("a") as f:
    print(json.dumps([base.name, (base / "AGENTS.md").read_text()]), file=f)
print(json.dumps(dict(type="system", subtype="init", session_id="fixture-static")), flush=True)
print(json.dumps(dict(type="result", result="synthetic", is_error=False)), flush=True)
sys.stdin.read()
'''


class Hub(Endpoint):
    def do_POST(self):
        hub = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim"):
            if hub.sent == len(JOBS) or hub.sent != len(hub.done):
                return self.answer({})
            aid, bot = JOBS[hub.sent]
            hub.sent += 1
            return self.answer(dict(attempt=dict(id=aid, lane="main", bot=bot, prompt="synthetic",
                lease_seconds=90, config=dict(runtime="claude"))))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=data["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = data["outcome"]
            if len(hub.done) == len(JOBS):
                hub.finished.set()
        self.answer({})


def seed(root, key):
    leaf = "bot-" + key
    base = root / "projects" / leaf
    base.mkdir(parents=True)
    git(root, leaf, "init", "-q", "-b", "main")
    files, links = {"AGENT.md": "# Ops\n"}, {}
    if key in ("pointer", "extra"):
        files.update({"AGENTS.md": POINTER if key == "pointer" else "Answer within a day.\n",
                      "CLAUDE.md": POINTER})
    elif key == "past":
        files["state.md"] = "Synthetic progress.\n"
    elif key == "steps":
        files.update({"AGENT.md": OLD, "state.md": "Synthetic progress.\n"})
    elif key == "section":
        files = {"AGENTS.md": f"{OLD}\n{OPEN}\nolder rules\n{CLOSE}\n", "state.md": "Synthetic progress.\n"}
    elif key == "elsewhere":
        links["AGENTS.md"] = "../../protected"
    elif key != "untracked":
        links = {"AGENTS.md": "AGENT.md", "CLAUDE.md": "AGENT.md"}
    for name, text in files.items():
        (base / name).write_text(text)
    for name, target in links.items():
        (base / name).symlink_to(target)
    git(root, leaf, "add", "--", ".")
    git(root, leaf, "commit", "-qm", "original")
    if key == "untracked":
        (base / "CLAUDE.md").symlink_to("AGENT.md")
    if key == "resumed":
        # An earlier refresh stopped after removing the links.
        for name in links:
            (base / name).unlink()
    if key in ("staged", "edited"):
        (base / "AGENT.md").write_text("human\n")
        if key == "staged":
            git(root, leaf, "add", "--", "AGENT.md")
    admin = (base / ".git").stat()
    (base / ".git/rattle-standing").write_text(json.dumps(dict(
        runner="fixture", bot="other" if key == "owner" else key, admin=f"{admin.st_dev}-{admin.st_ino}")))
    return "projects/" + leaf


def snapshot(root, key):
    """Names, links and contents of a checkout along with its commit and index."""
    leaf = "bot-" + key
    base = root / "projects" / leaf
    files = {p.name: os.readlink(p) if p.is_symlink() else p.read_text()
             for p in base.iterdir() if p.is_symlink() or p.is_file()}
    return (files, {n for n in files if (base / n).is_symlink()},
            git(root, leaf, "rev-parse", "HEAD"), git(root, leaf, "ls-files", "--stage"))


def migrated(root, key):
    leaf = "bot-" + key
    base = root / "projects" / leaf
    agents = base / "AGENTS.md"
    assert agents.is_file() and not agents.is_symlink(), key
    text = agents.read_text()
    assert text.count(OPEN) == 1 and text.endswith(CLOSE + "\n") and "older rules" not in text, key
    own = text.split(OPEN)[0]
    assert own == {"extra": "# Ops\n\nAnswer within a day.\n\n", "steps": NEW + "\n",
                   "section": NEW + "\n"}.get(key, "# Ops\n\n"), (key, own)
    for name in ("AGENT.md", "CLAUDE.md", "state.md"):
        assert not os.path.lexists(base / name), (key, name)
    expected = ["AGENTS.md"]
    if key in ("past", "steps", "section"):
        expected.append("memory/archive/state.md")
        assert (base / expected[1]).read_text() == "Synthetic progress.\n", key
    assert git(root, leaf, "ls-tree", "-r", "--name-only", "HEAD").splitlines() == expected, key
    assert git(root, leaf, "ls-tree", "HEAD", "--", "AGENTS.md").startswith("100644 blob "), key
    assert git(root, leaf, "show", "HEAD:AGENTS.md") == text, key
    assert git(root, leaf, "status", "--porcelain") == "", key
    # One commit for the migration, including after the repeated turns.
    assert git(root, leaf, "log", "--format=%s").splitlines() == [COMMIT, "original"], key
    return text


with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
      ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub):
    root = Path(tmp)
    (root / "protected").write_text("private")
    repos = {key: seed(root, key) for key in dict.fromkeys(bot for _, bot in JOBS)}
    before = {key: snapshot(root, key) for key in REFUSED}
    (root / "fake").mkdir()
    (root / "fake/claude.py").write_text(CHILD)
    (root / "runner.json").write_text(json.dumps(dict(projects_dir="projects", runner_id="fixture",
        token="synthetic", repos=repos, url=f"http://127.0.0.1:{hub.server_port}", capacity=1,
        synthetic_standing=True, synthetic_session_checkouts=True)))
    hub.sent, hub.done, hub.finished = 0, {}, threading.Event()
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
    runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", sys.argv[1], "run"],
                              stdout=subprocess.DEVNULL)
    try:
        assert hub.finished.wait(90), (runner.poll(), hub.sent, hub.done)
    finally:
        if runner.poll() is None:
            runner.terminate()
        code = runner.wait(timeout=12)
        hub.shutdown()
    outcomes = {aid: "failed" if aid in REFUSED else "completed" for aid, _ in JOBS}
    assert code == 0 and hub.done == outcomes, (code, hub.done)
    texts = {key: migrated(root, key) for key in dict.fromkeys(bot for _, bot in MOVED)}
    # The provider started only after migration, and never for a refused checkout.
    seen = [json.loads(line) for line in (root / "seen").read_text().splitlines()]
    assert seen == [["bot-" + bot, texts[bot]] for _, bot in MOVED]
    for key in REFUSED:
        assert snapshot(root, key) == before[key], key
    assert (root / "protected").read_text() == "private"
    print("Template pointers, status note, old steps and tracked links migrated once, five unsafe checkouts unchanged")
