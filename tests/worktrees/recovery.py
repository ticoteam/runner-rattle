"""Published history is represented only by private, generated local refs."""
from http.server import ThreadingHTTPServer
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from maintenance import Hub


class History(Hub):
    def do_GET(self):
        if self.path.endswith("/runners/me/worktrees"):
            return self.answer(dict(worktrees=[dict(spec, id=key, owner="bot:pi", task_status="open")
                                               for key, spec in self.server.links.items()]))
        self.answer([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if not self.path.endswith("/runners/heartbeat"):
            return self.answer({})
        hub = self.server
        rows = body.get("worktrees", [])
        if rows:
            hub.latest = rows
            if len(rows) == len(hub.links) and all(r.get("checkout_state") == "ready" or r.get("error")
                                                    for r in rows):
                hub.done.set()
                return self.answer(dict(turns_at_once=1))
        actions = [dict(action=verb, link_id=key) for key, verb in hub.actions.items()]
        self.answer(dict(turns_at_once=1, worktree_actions=actions))


def exercise(root, binary, supervisor, git):
    base = root / "projects/repos/history"
    base.mkdir()
    git(base, "init", "-q", "-b", "main")

    def commit(text):
        (base / "tracked").write_text(text)
        git(base, "add", "--", "tracked")
        git(base, "commit", "-qm", text)
        return git(base, "rev-parse", "HEAD")

    main = commit("main")
    git(base, "checkout", "-qb", "saved")
    published = commit("published")
    snapshot = commit("snapshot")
    latest = commit("latest")
    git(base, "checkout", "-qb", "independent", main)
    apart = commit("apart")
    git(base, "checkout", "-q", "main")
    links, actions, tips, originals = {}, {}, {}, {}

    def case(key, branch_tip, snapshot_tip, local_tip, target, *, mode="prepare", heads=None,
             new=False, occupied=False):
        old = f"task/{key}"
        alternate = f"new/{key}"
        fallback = f"fallback/{key}"
        branch = fallback if not branch_tip and not snapshot_tip else alternate if new else old
        policy = dict(branch=old, published_head=published, fallback_branch=fallback, new_branch=alternate)
        if heads is not None:
            policy["published_heads"] = heads
        refs = {f"refs/rattle/published/{key}": branch_tip, f"refs/rattle/wip/{key}": snapshot_tip,
                f"refs/heads/{old}": local_tip}
        if occupied:
            refs[f"refs/heads/{fallback}"] = main
        for ref, sha in refs.items():
            if sha:
                git(base, "update-ref", ref, sha)
                originals[ref] = sha
        links[key] = dict(task_id=key, repo="pi", bot="pi", branch=branch, path=f"tasks/history/{key}",
                          recovery=policy, setup_command="verify-index")
        actions[key] = mode
        tips[key] = target

    case("published", published, None, None, published)
    case("snapshot", published, snapshot, None, snapshot, mode="restore")
    case("advanced", latest, snapshot, published, latest, new=True, heads=[published, latest])
    case("missing", None, snapshot, None, snapshot)
    case("local", published, snapshot, latest, latest, mode="restore")
    case("neither", None, None, published, main)
    case("skipped", latest, apart, None, latest)
    case("diverged", published, None, apart, None)
    case("regressed", main, None, None, None)
    case("lagging", published, None, None, None, heads=[published, latest])
    case("occupied", None, None, published, None, occupied=True)
    case("old", latest, snapshot, published, None)
    cfg = dict(projects_dir="projects", runner_id="history", token="synthetic",
               repos=dict(pi="projects/repos/history"), synthetic_worktree_links=links)
    command = [sys.executable, supervisor, "--root", root, "--binary", binary]
    settings = root / "runner.json"
    with ThreadingHTTPServer(("127.0.0.1", 0), History) as hub:
        hub.links, hub.actions, hub.done, hub.latest = links, actions, threading.Event(), []
        cfg["url"] = f"http://127.0.0.1:{hub.server_port}"
        settings.write_text(json.dumps(cfg))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen(command + ["run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.done.wait(25), (runner.poll(), hub.latest)
            rows = {r["link_id"]: r for r in hub.latest}
        finally:
            runner.terminate()
            assert runner.wait(timeout=12) == 0
            hub.shutdown()
    for key, tip in tips.items():
        row = rows[key]
        tree = root / "projects" / links[key]["path"]
        marker = root / f"projects/.rattle-worktrees/{len(key)}-{key}-2-pi.json"
        if tip is None:
            assert row.get("error") and not marker.exists() and not tree.exists(), (key, row)
            ref = "refs/heads/" + links[key]["branch"]
            if ref not in originals:
                assert ref not in git(base, "for-each-ref", "--format=%(refname)").splitlines()
            continue
        assert row.get("state") == "present" and "error" not in row, (key, row)
        assert row["last_commit"] == git(tree, "rev-parse", "HEAD") == tip
        assert row["branch"] == git(tree, "symbolic-ref", "--short", "HEAD") == links[key]["branch"]
        assert (tree / "tracked").read_text() == git(base, "show", f"{tip}:tracked")
        proof = json.loads(marker.read_text())
        assert proof["recovery_branch_missing"] == (key == "neither")
        assert proof.get("snapshot_skipped") == (apart if key == "skipped" else None)
        assert proof.get("backup_head") == (None if key == "skipped" else
                                            originals.get(f"refs/rattle/wip/{key}"))
        assert "recovery_branch_missing" not in row and "snapshot_skipped" not in row
    for ref, original in originals.items():
        assert git(base, "rev-parse", ref) == original
    assert git(base, "rev-parse", "HEAD") == main and not git(base, "remote")
    print("loopback retired recovery, newest containing history, fallback and refusal passed")
    rebuilt(binary, supervisor, git)


def rebuilt(binary, supervisor, git):
    """Carry only the published and backup commits between generated disks.

    A local clone made by this fixture stands in for the hosted copy. The
    runner never fetches or publishes these refs itself.
    """
    wip, shared, branch = "refs/rattle/wip/move", "refs/rattle/published/move", "refs/heads/task/move"
    path = "tasks/move/app"

    class Disk:
        def __init__(self, folder, source=None, published=None):
            self.root = Path(folder)
            self.base = self.root / "projects/repos/app"
            self.tree = self.root / "projects" / path
            self.base.parent.mkdir(parents=True)
            self.link = dict(task_id="move", repo="app", bot="pi", link_id="move-app", path=path,
                             branch="task/move", setup_command="verify-index")
            if source:
                git(self.base.parent, "clone", "-q", "--no-local", "--single-branch", "--no-tags",
                    "--branch", "main", "--", str(source.base), "app")
                git(self.base, "remote", "remove", "origin")
                git(self.base, "fetch", "-q", "--no-tags", "--no-write-fetch-head", str(source.base),
                    f"{wip}:{wip}")
                git(self.base, "update-ref", shared, published)
                self.link["recovery"] = dict(branch="task/move", published_head=published,
                                             fallback_branch="task/move-recovery")
                assert self.ref(branch) is None and not self.tree.exists()

        def ref(self, name):
            for line in git(self.base, "for-each-ref", "--format=%(refname) %(objectname)").splitlines():
                ref, sha = line.split()
                if ref == name:
                    return sha

        def commit(self, name):
            (self.tree / name).write_text(name + "\n")
            return self.save(name)

        def save(self, name):
            git(self.tree, "add", "--", name)
            git(self.tree, "commit", "-qm", name)
            return git(self.tree, "rev-parse", "HEAD")

        def call(self, operation, *, ok=True, closed=False, refusal=None):
            (self.root / "runner.json").write_text(json.dumps(dict(
                projects_dir="projects", runner_id="disk", token="synthetic", bot="pi", task="move",
                task_closed=closed, synthetic_backup=True, repos=dict(app="projects/repos/app"),
                worktrees=dict(app=self.link), synthetic_worktree_links={"move-app": self.link})))
            child = subprocess.run([sys.executable, supervisor, "--root", str(self.root), "--binary", binary,
                                    "worktree", operation, "app"], capture_output=True, text=True, timeout=30)
            assert (child.returncode == 0) == ok, (operation, child.returncode, child.stdout, child.stderr)
            if refusal:
                assert not ok and refusal in child.stdout + child.stderr, (child.stdout, child.stderr)
            return json.loads(child.stdout.splitlines()[-1]) if ok else None

    def fresh():
        return tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp")

    with fresh() as a, fresh() as b, fresh() as c, fresh() as d:
        old = Disk(a)
        old.base.mkdir()
        git(old.base, "init", "-q", "-b", "main")
        (old.base / ".gitignore").write_text("ci-results/\n")
        git(old.base, "add", "--", ".gitignore")
        git(old.base, "commit", "-qm", "seed")
        seed = git(old.base, "rev-parse", "HEAD")
        assert old.call("add")["head"] == seed
        # A loose file is never saved implicitly. It blocks removal until the
        # task commits it, then the backup carries it with the earlier commit.
        (old.tree / "two.txt").write_text("two.txt\n")
        old.call("remove", ok=False, closed=True)
        assert (old.tree / "two.txt").read_text() == "two.txt\n" and old.ref(wip) is None
        published = old.commit("zero.txt")
        head = old.commit("one.txt")
        saved = old.save("two.txt")
        (old.tree / "ci-results").mkdir()
        (old.tree / "ci-results/junit.xml").write_text("<testsuite/>\n")
        assert old.call("backup")["backup_head"] == saved == old.ref(wip)
        old.call("remove", ok=False, closed=True)
        assert git(old.tree, "rev-parse", "HEAD") == saved

        # Only the older task commit was published. The backup is newer.
        new = Disk(b, old, published)
        row = new.call("restore")
        assert row["head"] == row["backup_head"] == saved != published
        assert git(new.tree, "rev-parse", "HEAD^") == head
        assert git(new.tree, "symbolic-ref", "--short", "HEAD") == "task/move"
        for name in ("zero.txt", "one.txt", "two.txt"):
            assert (new.tree / name).read_text() == name + "\n"
        assert not (new.tree / "ci-results").exists()
        assert (new.ref(wip), new.ref(shared)) == (saved, published)
        # The new disk can advance the copy it recovered.
        latest = new.commit("three.txt")
        assert new.call("backup")["backup_head"] == latest == new.ref(wip)
        new.call("remove", ok=False, closed=True)
        assert new.tree.is_dir()

        # Landing the work permits removal, but both saved refs outlive it.
        git(new.base, "merge", "-q", "--ff-only", latest)
        assert new.call("remove", closed=True)["state"] == "removed"
        assert not new.tree.exists()
        assert (new.ref(wip), new.ref(branch), new.ref(shared)) == (latest, latest, published)
        assert new.call("restore")["head"] == latest
        assert new.call("remove", closed=True)["state"] == "removed"
        assert new.ref(wip) == latest

        # Removed and landed work is still recoverable on another empty disk.
        third = Disk(c, new, published)
        assert third.call("restore")["head"] == latest
        assert (third.tree / "three.txt").read_text() == "three.txt\n"
        assert (third.ref(wip), third.ref(shared)) == (latest, published)

        # A separate backup history is reported, then kept through a later
        # backup attempt because this checkout never contained it.
        last = Disk(d, new, latest)
        apart = git(last.base, "commit-tree", "HEAD^{tree}", "-p", seed, "-m", "apart")
        git(last.base, "update-ref", wip, apart, latest)
        row = last.call("restore")
        assert row["head"] == latest and row["snapshot_skipped"] == apart and "backup_head" not in row
        ahead = last.commit("four.txt")
        last.call("backup", ok=False)
        assert last.ref(wip) == apart and git(last.tree, "rev-parse", "HEAD") == ahead
    print("backup retained after landed removal, recreated on fresh disks and advanced safely")
    import record
    record.exercise("refused_history", Disk, fresh, git)
