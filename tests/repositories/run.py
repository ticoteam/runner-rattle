"""Only Git repositories created by this script under owned temporary roots."""
import fcntl
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
ROOT = Path(__file__).resolve().parents[2]
BINARY = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT / "tests"))
from fixture_calls import record as record_call
from restart import Endpoint, PI
import burst
import backlog
import files
import gitrun
import instructions
import formats
import mirrors
import configuration
import partial
import assignment
import edits
import healing


def managed_assignments(root, work):
    record_call(assignment.exercise, root, work, create, git, BINARY)


def local_changes(root, work):
    record_call(edits.exercise, root, work, create, commit, git, fixture, BINARY)


def boundaries(root, work):
    record_call(files.exercise, root, work, BINARY)


def placement(root, work):
    record_call(burst.exercise, root, work, BINARY, git)


def catch_up(root, work):
    record_call(backlog.exercise, root, work, BINARY, git)


def instruction_links(root, work):
    record_call(instructions.exercise, root, work, create, git, fixture)


def instruction_recovery(root, work):
    record_call(healing.exercise, root, work, create, git, fixture)


def format_guard(root, work):
    record_call(formats.exercise, root, work, create, git, fixture)


def policy(**row):
    line = subprocess.check_output([BINARY, "--repositories"], input=json.dumps(row)+"\n",
                                   text=True, timeout=15)
    return json.loads(line)


def names():
    marker = dict(schema=1, z="café", a=None, nested=[{"β": True, "c": "\x7f\b\f\n😃"}])
    assert policy(op="marker", value=marker)["text"] == json.dumps(marker, sort_keys=True, separators=(",", ":"))
    case = policy(op="name", value="Demo/Runner", origin="git@github.com:demo/runner.git")
    assert case == dict(folder="Demo__Runner", base="demo__runner",
                        address="https://github.com/Demo/Runner.git", github_origin=True, matches=False)
    for value in ("", ".", "../x", "x/..", "/bad", "https://user@example.invalid/x",
                  "ssh://user:password@example.invalid/a", "file://elsewhere/repo",
                  "https://example.invalid/team/repo?x", "too long"):
        assert "error" in policy(op="name", value=value)
    for value in ("https://example.invalid/team/repo.git", "ssh://git@example.invalid/team/repo",
                  "file:///local/team/repo", "example.invalid:team/repo.git",
                  "https://example.invalid/"+"a"*80+"/team/repo.git"):
        row = policy(op="name", value=value, origin=value+"/")
        short = hashlib.sha256(value.encode()).hexdigest()[:12]
        assert row["matches"] and row["folder"] == f"team__repo-{short}"
    assert not policy(op="name", value="Demo/Runner",
                      origin="https://badgithub.com/demo/runner")["github_origin"]


def groups():
    def checkout(path, acl="absent", **changes):
        return dict(dict(path=path, owner="bot", mode=0o2770, gid=301,
                         checkout=True, acl=acl), **changes)

    roots = [checkout("a"), checkout("b", "group-denied"), checkout("c", fresh=True),
             checkout("d", fail="acl"), checkout("e", fail="mode"),
             checkout("f", "unknown", owner="runner"), checkout("g", owner="runner")]
    row = policy(op="groups", roots=roots, map="malformed", complete=True, system=[20000],
                 actions=[dict(uid=11, op="grant", paths=["a", "a", "d"]),
                          dict(uid=11, op="grant", paths=["b"]), dict(uid=12, op="grant", paths=["c"]),
                          dict(uid=12, op="revoke")])
    a, b, c, d, e, f, g = row["roots"]
    assert row["lost"] and f["unresolved"] and g["owner"] == "bot"
    assert a["gid"] == 20001 and a["borrow_gid"] == 301 and a["mode"] == 0o2770
    assert b["gid"] == b["borrow_gid"] != 301 and c["borrow_gid"] != 301
    assert row["grants"] == {"11": [20001, 20002]} and d["gid"] == 301 and e["gid"] != 301
    again = policy(op="groups", roots=[checkout("b"), checkout("a"), checkout("other", gid=a["gid"])],
                   map=row["map"], lost=True, complete=True)
    assert not again["lost"] and again["map"]["a"] == 20001 and again["map"]["b"] == 20002
    assert again["map"]["other"] != 20001
    assert "error" in policy(op="groups", roots=[checkout("link", symlink=True)])
    # All permissions and failures below are observations for the policy
    # model. No chown, setgroups or ACL operations run on this host.
    assert not policy(op="groups")["lost"]
    assert policy(op="groups", map={"bad": -1})["lost"]
    observations = [
        checkout("refuse", mode=0o775, fail="group"),
        checkout("unknown", "unknown", mode=0o775),
        checkout("no-acl", mode=0o775),
        checkout("denied", "group-full", user_permissions=[7, 0]),
        checkout("read-only", "group-full", user_permissions=[5]),
        checkout("full", "group-full", user_permissions=[7, 7]),
        checkout("unreadable", probe="denied", owner="runner"),
    ]
    decision = policy(op="groups", roots=observations, lost=True, complete=True,
                      actions=[dict(uid=42, op="grant", paths=["refuse", "unreadable"])])
    refused, unknown, plain, denied, limited, full, unresolved = decision["roots"]
    assert refused["failed"] and refused["owner"] == "bot"
    assert refused["gid"] == 301 and refused["mode"] == 0o775
    assert decision["grants"]["42"] == [] and decision["lost"] and unresolved["unresolved"]
    assert unresolved["owner"] == "runner" and "unreadable" not in decision["map"]
    assert plain["borrow_gid"] == full["borrow_gid"] == 301
    for root in [unknown, denied, limited]:
        assert root["borrow_gid"] == root["gid"] != 301
    # Retain a lost-map flag across partial scans even if another directory
    # produced a valid map. Missing folders alone can finish the scan.
    saved = dict(op="groups", map="unreadable", roots=[checkout("seen")], complete=True)
    for partial in [["denied"], ["ok", "entry-error"]]:
        scan = policy(**saved, listings=partial)
        assert scan["lost"] and scan["map"]["seen"] == 20000
        saved.update(map=scan["map"], lost=scan["lost"])
    assert not policy(**saved, listings=["missing", "not-directory", "ok"])["lost"]


def git(cwd, *args, identity=None):
    author = identity or dict(GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="author@example.invalid",
                              GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
    assert set(author) == {"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"}
    return subprocess.check_output(["/usr/bin/git", *args], cwd=cwd, text=True, timeout=15,
        env=dict(HOME=str(cwd), PATH="/usr/bin:/bin", LANG="C.UTF-8",
                 GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0",
                 GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                 **author)).strip()


def commit(path, value):
    (path / "data.txt").write_text(value)
    git(path, "add", "--", "data.txt")
    git(path, "commit", "-qm", "synthetic")
    return git(path, "rev-parse", "HEAD")


def create(path):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    commit(path, "first")


def identities(root, work):
    local = work / "identity"
    create(local)
    default = ("Tico", "runner@bots.tico.invalid")
    bot = ("Fixture Writer", "writer@bots.tico.invalid")
    recorder = ("Fixture Recorder", "recorder@bots.tico.invalid")
    for author, committer, expected in ((None, None, default + default),
                                        (bot, None, bot + bot),
                                        (None, recorder, recorder + recorder),
                                        (bot, recorder, bot + recorder)):
        fields = dict(IGNORED="fixture", GIT_AUTHOR_NAME="")
        if author:
            fields.update(GIT_AUTHOR_NAME=author[0], GIT_AUTHOR_EMAIL=author[1])
        if committer:
            fields.update(GIT_COMMITTER_NAME=committer[0], GIT_COMMITTER_EMAIL=committer[1])
        identity = policy(op="identity", fields=fields)
        git(local, "commit", "--allow-empty", "-qm", "generated", identity=identity)
        assert git(local, "log", "-1", "--format=%an|%ae|%cn|%ce") == "|".join(expected)
    assert "error" in policy(op="identity", fields={"GIT_AUTHOR_EMAIL": "outside@example.invalid"})


def fixture(root, **request):
    (root / "repository-fixture.json").write_text(json.dumps(request))
    reply = subprocess.check_output([sys.executable, ROOT / "supervisor.py",
        "--binary", BINARY, "--root", root, "--repositories-git"], text=True, timeout=45)
    return json.loads(reply)


def gates(root, work):
    def probe(candidate):
        return fixture(root, op="probe", candidate=candidate)

    protected = work / "protected"
    create(protected)
    # Inert marker files only. These names never enter PATH.
    for name in ["current", "different", "ordinary", "alias", "missing", "broken"]:
        tools = work / "tools" / name
        tools.mkdir(parents=True)
        if name == "missing":
            continue
        leaf = "tico-runner" if name in ("different", "broken") else "runner-rattle"
        if name == "ordinary":
            (tools / "gh").touch(mode=0o600)
        else:
            if name != "broken":
                (tools / leaf).touch(mode=0o600)
            (tools / "gh").symlink_to(leaf)
    assert fixture(root, op="shims") == dict(current=True, different=True, ordinary=False,
                                           alias=False, missing=False, broken=False)
    other = work / "other"
    create(other)
    assert probe("other") == dict(safe=True)
    assert "error" in probe("protected") and "error" in probe("../x")
    (work / "alias").symlink_to(protected)
    assert "error" in probe("alias")
    git(protected, "worktree", "add", "-q", "--detach", str(work/"linked"))
    assert "error" in probe("linked")
    git(other, "worktree", "add", "-q", "--detach", str(work/"own-link"))
    assert probe("own-link") == dict(safe=True)
    admin = other / ".git"
    gate = admin / "tico-lock-recovery"
    assert fixture(root, op="release", candidate="own-link") == dict(safe=True)
    with gate.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert "busy" in probe("other")["error"] and "busy" in probe("own-link")["error"]
    assert probe("other")["safe"]
    for name in ("config.lock", "index.lock", "refs/heads/main.lock", "worktrees/own-link/index.lock"):
        path = admin / name
        path.write_text("held")
        assert "lock" in probe("other")["error"]
        then = time.time() - 2040
        os.utime(path, (then, then))
        assert "minutes old" in probe("other")["error"] and path.read_text() == "held"
        replacement = path.with_name("new-lock")
        replacement.write_text("new")
        replacement.replace(path)
        assert probe("other")["error"] == "Git lock present" and path.read_text() == "new"
        path.unlink()
    hook = admin / "hooks/pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o700)
    assert "hook" in probe("other")["error"]
    hook.unlink()
    gate.unlink()
    os.mkfifo(gate)
    assert "error" in probe("other")
    gate.unlink()
    os.link(admin/"HEAD", gate)
    assert "error" in probe("other")
    gate.unlink()
    local_config = admin / "config"
    saved = local_config.read_text()
    original_mode = local_config.stat().st_mode & 0o777
    try:
        tag = saved + '\n[remote "origin"]\n  tagOpt = '
        local_config.write_text(tag + '--no-tags\n')
        assert probe("other") == dict(safe=True)
        for value in ("--tags", "--NO-TAGS", "--no-tags extra", "unused"):
            local_config.write_text(tag + value + "\n")
            assert "configuration" in probe("other")["error"]
        local_config.write_text(saved + "\n[core]\n  tagOpt = --no-tags\n")
        assert "configuration" in probe("other")["error"]
        for section, key in (("http", "proxy"), ("http", "sslCAInfo"), ("credential", "helper"),
                             ("core", "hooksPath"), ("core", "fsmonitor"), ("include", "path"),
                             ('remote "origin"', "uploadpack"), ('filter "fixture"', "clean"),
                             ('url "file:///fixture"', "insteadOf"), ("alias", "fixture")):
            local_config.write_text(saved + f'\n[{section}]\n  {key} = unused\n')
            assert "configuration" in probe("other")["error"]
            assert "configuration" in probe("own-link")["error"]
        local_config.write_text(saved)
        local_config.chmod(0o666)
        assert "configuration" in probe("other")["error"]
    finally:
        local_config.chmod(original_mode)
        local_config.write_text(saved)
    if os.geteuid() != 0:
        original_mode = other.stat().st_mode & 0o777
        try:
            other.chmod(0)
            assert "error" in probe("other")
        finally:
            other.chmod(original_mode)
    config = protected / ".git/config"
    saved = config.read_bytes()
    config.write_bytes(b"[bad")
    assert "error" in probe("other")
    config.write_bytes(saved)
    assert probe("other")["safe"]
    gitrun.probes(root, BINARY)


def synchronize(root, work):
    source = work / "sources/sample"
    create(source)
    repo = dict(full_name="Demo/Runner", source="sample")
    check = lambda now, **kw: fixture(root, op="sync", now=now, repositories=[repo], **kw)
    before = fixture(root, op="inspect", repositories=[repo])
    assert before["rows"][0]["state"] == "cloning" and not (work/"bases").exists()
    synced = check(100)
    assert synced["selected"] == "demo/runner" and synced["rows"][0]["state"] == "ready", synced
    assert set(synced["rows"][0]) == {"state", "full_name", "size_mb", "last_fetch"}
    base, mirror = work/"bases/demo__runner", work/"mirrors/demo__runner"
    assert git(mirror, "rev-parse", "--is-bare-repository") == "true"
    assert (base/"data.txt").read_text() == "first"
    after = commit(source, "second")
    assert "selected" not in check(999)
    updated = check(1000)
    assert updated["rows"][0]["state"] == "ready", updated
    assert git(base, "rev-parse", "HEAD") == git(mirror, "rev-parse", "HEAD") == after
    commit(source, "third")
    edited = base/"data.txt"
    edited.write_text("fixture edit")
    failure = check(1900)
    assert failure["rows"][0]["state"] == "failed" and edited.read_text() == "fixture edit"
    assert "selected" not in check(2199)
    assert check(2200)["rows"][0]["state"] == "failed"
    assert "selected" not in check(2799)
    edited.write_text("second")
    assert check(2800)["rows"][0]["state"] == "ready"
    assert edited.read_text() == "third"
    lock = mirror/"refs/heads/main.lock"
    lock.parent.mkdir(exist_ok=True, parents=True)
    lock.write_text("busy")
    assert "lock" in check(3700)["rows"][0]["error"] and lock.read_text() == "busy"
    lock.unlink()
    assert check(3701, force=True)["rows"][0]["state"] == "ready"
    assert not fixture(root, op="sync", now=8000)["rows"]
    remove = lambda now: fixture(root, op="sync", now=now, repositories=[])["rows"][0]
    assert remove(9000)["state"] == "ready"
    day = 86400
    assert remove(9000+30*day-1)["state"] == "ready"
    git(base, "branch", "private-fixture")
    assert "references" in remove(9000+30*day)["error"] and base.is_dir()
    git(base, "branch", "-d", "private-fixture")
    assert remove(9001+30*day)["state"] == "removed" and mirror.is_dir()
    assert not base.exists() and (work/"retained/demo__runner/data.txt").read_text() == "third"


def adopt(root, work):
    source = work / "sources/sample"
    create(source)
    base = work / "bases/team__demo"
    base.parent.mkdir()
    git(work, "clone", "-q", "--no-local", "--", str(source), str(base))
    repo = dict(full_name="team/demo", source="sample")
    first = fixture(root, op="sync", now=1, repositories=[repo])
    assert "unmanaged" in first["rows"][0]["error"]
    repo["adopt"] = True
    ready = fixture(root, op="sync", now=2, repositories=[repo], force=True)
    assert ready["rows"][0]["state"] == "ready", ready
    marker = base / ".git/tico-managed"
    recorded = json.loads(marker.read_text())
    assert recorded["adopted"]
    assert marker.read_text() == json.dumps(recorded, sort_keys=True, separators=(",", ":"))
    destination = base / ".git/config"
    original = destination.read_bytes()
    broken = original + b"\n[broken\n"
    before = (base / ".git/index").read_bytes()
    destination.write_bytes(broken)
    failed = fixture(root, op="sync", now=2, repositories=[repo], force=True)
    assert "configuration" in failed["rows"][0]["error"]
    assert destination.read_bytes() == broken and str(source).encode() in broken
    assert (base / ".git/index").read_bytes() == before
    assert not (base / ".git/config.lock").exists()
    destination.write_bytes(original)
    assert fixture(root, op="sync", now=2, repositories=[repo], force=True)["rows"][0]["state"] == "ready"
    fixture(root, op="sync", now=3, repositories=[])
    fixture(root, op="sync", now=3+30*86400, repositories=[])
    assert not marker.exists() and (base / "data.txt").read_text() == "first"


def independent(root, work):
    source = work / "sources/second"
    create(source)
    repos = [dict(full_name="team/first", source="missing"), dict(full_name="team/second", source="second")]
    with (work / "team__first.sync").open("w") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = fixture(root, op="sync", now=0, repositories=repos)
        assert result["selected"] == "team/second" and result["rows"][1]["state"] == "ready", result
    for i in range(9):
        fixture(root, op="sync", now=i+1, repositories=[repos[0]], force=True)
        index = json.loads((work / "index.json").read_text())
        assert index["team/first"]["retry_delay"] == min(300 * 2**i, 21600)
    base = work / "bases/team__second"
    marker = base / ".git/tico-managed"
    marker.unlink()
    os.mkfifo(marker)
    bad = fixture(root, op="sync", now=30, repositories=[repos[1]], force=True)
    assert bad["rows"][0]["state"] == "failed" and marker.is_fifo()
    config = work / "mirrors/team__second/config"
    config.write_bytes(b"[malformed")
    bad = fixture(root, op="sync", now=31, repositories=[repos[1]], force=True)
    assert bad["rows"][0]["state"] == "failed" and config.read_bytes() == b"[malformed"


class RepositoryHub(Endpoint):
    def do_GET(self):
        if self.path.endswith("/runners/me/repositories"):
            self.server.lists += 1
            return self.answer(dict(repositories=[dict(full_name="Demo/Runner", source="wrong"),
                                                  dict(full_name="Ignore/Missing", source="sample")]))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            if body.get("repositories"):
                hub.report = body["repositories"]
            return self.answer(dict(turns_at_once=1))
        if self.path.endswith("/jobs/claim") and hub.report and not hub.claimed:
            hub.claimed = True
            return self.answer(dict(attempt=dict(id="managed", bot="pi", prompt="synthetic",
                                                 config=dict(runtime="pi"), lease_seconds=90)))
        if self.path.endswith("/managed/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/managed/complete"):
            hub.outcome = body.get("outcome")
            hub.done.set()
        self.answer({})


def managed_runner(root, work):
    create(work / "sources/sample")
    (root / "fake").mkdir()
    (root / "append").touch()
    program = PI.replace("with (home/'starts')", "(home/'observed').write_text(str(pathlib.Path.cwd().relative_to(home)))\nwith (home/'starts')")
    (root / "fake/pi.py").write_text(program)
    with ThreadingHTTPServer(("127.0.0.1", 0), RepositoryHub) as hub:
        hub.report, hub.claimed, hub.done, hub.lists = [], False, threading.Event(), 0
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="test", token="synthetic",
                   projects_dir="projects", synthetic_repository_sources={"demo/runner": "sample"},
                   synthetic_repository_bots={"pi": "demo/runner"})
        (root / "runner.json").write_text(json.dumps(cfg))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        proc = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root,
                                 "--binary", BINARY, "run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(15), (proc.poll(), hub.lists, hub.report)
            assert hub.outcome == "completed"
            assert len(hub.report) == 1 and hub.report[0]["state"] == "cloned"
            assert set(hub.report[0]) <= {"full_name", "state", "last_fetch", "size_mb", "error"}
            assert hub.report[0]["last_fetch"].endswith("+00:00")
            assert (root / "observed").read_text() == "repository-fixture/bases/demo__runner"
            assert not (work / "bases/ignore__missing").exists()
        finally:
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            hub.shutdown()


names()
groups()
record_call(mirrors.exercise, BINARY, create, git, fixture)
record_call(configuration.exercise, BINARY, create, git, fixture)
record_call(partial.exercise, BINARY, create, git, fixture)
for test in (gates, synchronize, adopt, independent, managed_runner, managed_assignments, local_changes, gitrun.exercise, identities,
             boundaries, placement, catch_up, instruction_links, instruction_recovery, format_guard):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as temporary:
        root = Path(temporary)
        work = root / "repository-fixture"
        work.mkdir()
        if test is gitrun.exercise:
            record_call(test, root, work)
        else:
            test(root, work)
        print("local repository fixture passed", test.__name__, flush=True)
