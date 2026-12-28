"""Published history is represented only by private, generated local refs."""
from http.server import ThreadingHTTPServer
import json
import subprocess
import sys
import threading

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
        assert "recovery_branch_missing" not in row and "snapshot_skipped" not in row
    for ref, original in originals.items():
        assert git(base, "rev-parse", ref) == original
    assert git(base, "rev-parse", "HEAD") == main and not git(base, "remote")
    print("loopback retired recovery, newest containing history, fallback and refusal passed")
