"""Retry times and ownership of saved copies in sealed local repositories.

Every phase starts a fresh runner, so each wait comes from the record beside
the worktree. The test moves that record's time back instead of sleeping.
"""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from maintenance import Hub

HOST = str(Path(__file__).resolve().parents[2] / "supervisor.py")
WIP = "refs/rattle/wip/"
MINUTE = 60_000
PREFIX = "Unpushed commits not backed up: "


def wrapped():
    """Make Git wait for an update on an empty pipe until the real deadline."""
    source = Path(HOST).parent
    sys.path.insert(0, str(source))
    import supervisor
    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    original = subprocess.Popen
    root = Path(sys.argv[sys.argv.index("--root") + 1])

    def delayed(args, **kw):
        if (args[:3] == ["/usr/bin/git", "update-ref", "--no-deref"] and args[3].startswith(WIP)
                and (root / "stall").exists() and not args[3].endswith("/healthy")):
            kw["stdin"] = subprocess.PIPE
            child = original(args[:2] + ["--stdin"], **kw)
            with (root / "stalled").open("a") as out:
                print(args[3].removeprefix(WIP), child.pid, file=out)
            return child
        return original(args, **kw)

    supervisor.subprocess.Popen = delayed
    capture = supervisor.git_capture

    def limited(proc, cancelled, **kw):
        if proc.args[-1] == "--stdin" and (root / "short").exists():
            kw["timeout"] = 5
        return capture(proc, cancelled, **kw)

    supervisor.git_capture = limited
    if not (root / "short").exists():
        return supervisor.main()

    # Let a completed write encounter another writer's lock. It stays
    # through receipt delivery and leaves on the next supervisor request.
    action = supervisor.Processes.action
    lock = root / "projects/repos/app/.git/probe.lock"
    receipt = root / "lock-released"
    held = None

    def release():
        nonlocal held
        if held is not None:
            import os
            with held:
                info = lock.lstat()
                assert info.st_nlink == 1 and os.path.samestat(info, os.fstat(held.fileno()))
                lock.unlink()
            held = None
            receipt.touch()

    def probe(self, req):
        nonlocal held
        release()
        reply = action(self, req)
        if req["op"] == "poll" and not receipt.exists():
            ids = [e["id"] for e in reply["events"] if e["op"] == "exit"
                   and e.get("timed_out") and e["id"].startswith("svc-copy-")]
            if ids:
                held = lock.open("x")
                print("copy lock held at timeout", ids, file=sys.stderr, flush=True)
        return reply

    supervisor.Processes.action = probe
    try:
        return supervisor.main()
    finally:
        release()


class Reports(Hub):
    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            return self.answer(dict(worktrees=[dict(self.server.link, id="retry", owner="bot:pi",
                                                    task_status="open")]))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        if body.get("worktrees"):
            self.server.rows.append(body["worktrees"][0])
            if self.server.accept(body["worktrees"][0]):
                self.server.reported.set()
        self.answer(dict(turns_at_once=1))


class Fixture:
    def __init__(self, folder, binary):
        self.root, self.binary = Path(folder), binary
        self.base = self.root / "projects/repos/app"
        self.base.mkdir(parents=True)
        self.git(self.base, "init", "-q", "-b", "main")
        self.git(self.base, "commit", "--allow-empty", "-qm", "seed")
        self.seed = self.git(self.base, "rev-parse", "HEAD")

    def git(self, cwd, *args):
        return subprocess.check_output(["/usr/bin/git", *args], cwd=cwd, text=True, timeout=10,
            env=dict(PATH="/usr/bin:/bin", HOME=str(self.root), GIT_CONFIG_GLOBAL="/dev/null",
                     GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                     GIT_AUTHOR_NAME="Synthetic", GIT_AUTHOR_EMAIL="synthetic@example.invalid",
                     GIT_COMMITTER_NAME="Synthetic", GIT_COMMITTER_EMAIL="synthetic@example.invalid")).strip()

    def link(self, task):
        return dict(task_id=task, repo="app", bot="pi", link_id=task, path=f"tasks/{task}/app",
                    branch=f"task/{task}", setup_command="verify-index")

    def tree(self, task):
        return self.root / f"projects/tasks/{task}/app"

    def mark(self, task):
        pointer = (self.tree(task) / ".git").read_text().strip().removeprefix("gitdir: ")
        return Path(pointer) / "rattle-copy"

    def commit(self, task, text):
        tree = self.tree(task)
        self.git(tree, "commit", "--allow-empty", "-qm", text)
        return self.git(tree, "rev-parse", "HEAD")

    def ref(self, name):
        rows = self.git(self.base, "for-each-ref", "--format=%(refname) %(objectname)").splitlines()
        return dict(row.split() for row in rows).get(name)

    def config(self, **fields):
        (self.root / "runner.json").write_text(json.dumps(dict(
            projects_dir="projects", runner_id="copies", token="synthetic", bot="pi",
            synthetic_backup=True, repos=dict(app="projects/repos/app"), **fields)))

    def call(self, task, operation, ok=True, **fields):
        self.config(task=task, worktrees=dict(app=self.link(task)), **fields)
        child = subprocess.run([sys.executable, HOST, "--root", str(self.root), "--binary", self.binary,
                                "worktree", operation, "app"], capture_output=True, text=True, timeout=30)
        assert (child.returncode == 0) == ok, (operation, child.returncode, child.stdout, child.stderr)
        return json.loads(child.stdout.splitlines()[-1]) if ok else None

    def age(self, minutes):
        """Move the generated record back, a little past whole minutes."""
        path = self.mark("retry")
        row = json.loads(path.read_text())
        row["at_ms"] = int(time.time() * 1000) - minutes * MINUTE - 1000
        path.write_text(json.dumps(row))
        return row

    def once(self, during=None, accept=lambda row: True):
        """Keep intermediate reports while awaiting the requested outcome."""
        with ThreadingHTTPServer(("127.0.0.1", 0), Reports) as hub:
            hub.link, hub.rows, hub.reported = self.link("retry"), [], threading.Event()
            hub.accept = accept
            self.config(url=f"http://127.0.0.1:{hub.server_port}",
                        synthetic_worktree_links=dict(retry=self.link("retry")))
            threading.Thread(target=hub.serve_forever, daemon=True).start()
            runner = subprocess.Popen([sys.executable, __file__, "--root", str(self.root),
                                       "--binary", self.binary, "run"], stdout=subprocess.DEVNULL)
            try:
                if during:
                    during()
                assert hub.reported.wait(60), runner.poll()
                row = next(row for row in hub.rows if accept(row))
                if during:
                    assert any(r.get("last_commit") == row["last_commit"] and "backup_error" not in r
                               for r in hub.rows[:-1]), hub.rows
                    assert len((self.root / "stalled").read_text().splitlines()) == 1
                assert row["link_id"] == "retry" and row["state"] == "present", row
                assert "error" not in row, row
                return row
            finally:
                runner.terminate()
                assert runner.wait(timeout=10) == 0
                hub.shutdown()


def retries(fix):
    """Pinned gittests.rs:4412, with the scheduler's timeout case."""
    wip = WIP + "retry"
    fix.call("retry", "add")
    tree = fix.tree("retry")
    first = fix.commit("retry", "one")
    other = fix.git(fix.base, "commit-tree", "HEAD^{tree}", "-p", fix.seed, "-m", "other work")
    fix.git(fix.base, "update-ref", wip, other)

    # The refusal is reported and recorded, and the checkout is unchanged.
    row = fix.once()
    shown = row["backup_error"]
    assert shown.startswith(PREFIX) and "holds other work" in shown, shown
    assert (row["ahead"], row["last_commit"]) == (1, first) and "backed_up" not in row
    assert fix.ref(wip) == other and fix.git(tree, "rev-parse", "HEAD") == first
    saved = json.loads(fix.mark("retry").read_text())
    assert saved["reason"] and saved["timed_out"] is False

    # A restart keeps the reason and the hour, even once a copy could succeed
    # and with a newer commit waiting.
    fix.git(fix.base, "update-ref", "-d", wip, other)
    second = fix.commit("retry", "two")
    record = fix.mark("retry")
    record.write_text("{")
    assert fix.once()["backup_error"].startswith(PREFIX)
    assert fix.ref(wip) is None and record.read_text() == "{"
    record.write_text(json.dumps(saved))
    before = fix.age(30)
    row = fix.once()
    assert row["backup_error"] == shown and row["last_commit"] == second, row
    assert fix.ref(wip) is None and json.loads(fix.mark("retry").read_text()) == before
    fix.age(60)
    row = fix.once(accept=lambda r: r.get("backed_up") == second)
    assert row["backed_up"] == second == fix.ref(wip) and "backup_error" not in row, row
    assert json.loads(fix.mark("retry").read_text())["reason"] == ""

    # A successful copy is followed by five minutes, also after a restart.
    third = fix.commit("retry", "three")
    fix.age(4)
    row = fix.once()
    assert row["backed_up"] == second == fix.ref(wip) and "backup_error" not in row, row
    fix.age(5)
    assert fix.once(accept=lambda r: r.get("backed_up") == third)["backed_up"] == third == fix.ref(wip)

    # Git is stopped at its deadline. The copy stays where it was, unrelated
    # Git work in the checkout continues, and the next try is in five minutes.
    fourth = fix.commit("retry", "four")
    fix.age(5)
    (fix.root / "stall").touch()

    def held():
        until = time.monotonic() + 20
        while not (fix.root / "stalled").exists():
            assert time.monotonic() < until, "copy never reached Git"
            time.sleep(.05)
        assert fix.git(tree, "status", "--porcelain") == ""

    row = fix.once(held, accept=lambda r: "backup_error" in r)
    (fix.root / "stall").unlink()
    late = row["backup_error"]
    assert late.startswith(PREFIX) and "in time" in late and row["backed_up"] == third, row
    assert fix.ref(wip) == third and fix.git(tree, "rev-parse", "HEAD") == fourth
    assert json.loads(fix.mark("retry").read_text())["timed_out"] is True
    fix.age(4)
    assert fix.once()["backup_error"] == late and fix.ref(wip) == third
    fix.age(5)
    row = fix.once(accept=lambda r: r.get("backed_up") == fourth)
    assert row["backed_up"] == fourth == fix.ref(wip) and "backup_error" not in row, row

    # Work that reached the base needs no copy and clears an old failure.
    fifth = fix.commit("retry", "five")
    record = fix.mark("retry")
    record.write_text(json.dumps(dict(saved, at_ms=int(time.time() * 1000))))
    assert fix.once()["backup_error"] == shown
    fix.git(fix.base, "merge", "-q", "--ff-only", fifth)
    row = fix.once()
    assert row["ahead"] == 0 and "backup_error" not in row and fix.ref(wip) == fourth, row
    assert json.loads(record.read_text())["reason"] == ""


def ownership(fix):
    """Pinned gittests.rs:4502, 4570 and 4647 with local refs, never a push."""
    wip = WIP + "owned"
    start = fix.call("owned", "add")["head"]
    tree = fix.tree("owned")
    first = fix.commit("owned", "one")

    # An older commit of this history moves forward without a known copy.
    fix.git(fix.base, "update-ref", wip, start)
    assert fix.call("owned", "backup")["backup_head"] == first == fix.ref(wip)
    # So does the copy this task saved last, after the commit is rewritten.
    fix.git(tree, "commit", "--amend", "--allow-empty", "-qm", "rewritten")
    second = fix.git(tree, "rev-parse", "HEAD")
    assert second != first and fix.call("owned", "backup")["backup_head"] == second == fix.ref(wip)
    # Another writer's commit does not, and the task keeps its own work.
    other = fix.git(fix.base, "commit-tree", "HEAD^{tree}", "-p", start, "-m", "other work")
    fix.git(fix.base, "update-ref", wip, other, second)
    third = fix.commit("owned", "three")
    fix.call("owned", "backup", ok=False)
    assert fix.ref(wip) == other and fix.git(tree, "rev-parse", "HEAD") == third

    # A saved copy that leads to another branch must not move that branch,
    # nor create it when it does not exist.
    fix.git(fix.base, "update-ref", "-d", wip, other)
    fix.git(fix.base, "branch", "victim", start)
    for name in ("victim", "absent"):
        fix.git(fix.base, "symbolic-ref", wip, f"refs/heads/{name}")
        fix.call("owned", "backup", ok=False)
        assert fix.git(fix.base, "symbolic-ref", wip) == f"refs/heads/{name}"
        fix.git(fix.base, "symbolic-ref", "-d", wip)
    assert fix.ref("refs/heads/victim") == start and fix.ref("refs/heads/absent") is None

    # Redirected destinations are refused before a ref is written anywhere.
    # A plain origin naming another repository receives nothing either.
    elsewhere = fix.root / "elsewhere"
    elsewhere.mkdir()
    fix.git(elsewhere, "init", "-q", "--bare")
    fix.git(fix.base, "remote", "add", "origin", str(elsewhere))
    for key in ("remote.origin.pushurl", f"url.{elsewhere}.insteadOf"):
        fix.git(fix.base, "config", key, str(elsewhere))
        fix.call("owned", "backup", ok=False)
        assert fix.ref(wip) is None
        fix.git(fix.base, "config", "--unset-all", key)
        if key.startswith("url."):
            # Older Git leaves the emptied section behind.
            config = fix.base / ".git/config"
            config.write_text("".join(line for line in config.read_text().splitlines(True)
                                      if not line.startswith("[url ")))
    assert fix.call("owned", "backup")["backup_head"] == third == fix.ref(wip)
    assert fix.git(elsewhere, "for-each-ref") == ""

    # A copy is not published work, even fetched back and set as upstream.
    fix.git(fix.base, "update-ref", "refs/remotes/origin/wip/owned", third)
    fix.git(tree, "branch", "-q", "--set-upstream-to", "origin/wip/owned")
    assert fix.call("owned", "inspect")["unpushed"] == 2
    fix.call("owned", "remove", ok=False, task_closed=True)
    assert tree.is_dir() and fix.git(tree, "rev-parse", "HEAD") == third


def exercise(binary):
    for check in (retries, ownership):
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder:
            check(Fixture(folder, str(Path(binary).resolve())))
    print("copy retry times across restarts, a stopped update, ref ownership and unpublished copies passed")


if __name__ == "__main__":
    if "--root" in sys.argv:
        sys.exit(wrapped())
    exercise(sys.argv[1])
