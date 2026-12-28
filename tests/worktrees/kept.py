"""Recover marked local files through real loopback maintenance actions."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import select
import subprocess
import sys
import threading

from maintenance import Hub


class Restore(Hub):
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
            if len(rows) == len(hub.links) and all(r.get("checkout_state") == "ready" for r in rows):
                hub.ready.set()
        self.answer(dict(turns_at_once=1, worktree_actions=[
            dict(link_id=key, action="restore") for key in hub.links]))


def interrupt(root, binary):
    """Stop immediately after the move, before Git receives its add request."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from supervisor import Processes
    host = Processes(root)
    runner = subprocess.Popen([binary, "worktree", "restore", "pi"], cwd=root, env=host.env,
                              text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    host.caller = runner
    try:
        for _ in range(32):
            assert select.select([runner.stdout], [], [], 8)[0]
            line = runner.stdout.readline()
            assert line.startswith("@"), "missing Git operation before interrupted restore"
            request = json.loads(line[1:])
            if request["op"] == "git" and request["args"][:2] == ["worktree", "add"]:
                runner.kill()
                runner.wait(timeout=5)
                return
            assert request["op"] in ("git", "sha256")
            runner.stdin.write(json.dumps(host.action(request)) + "\n")
            runner.stdin.flush()
        raise AssertionError("too many restore requests")
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait(timeout=5)
        runner.stdin.close()
        runner.stdout.close()
        host.writer.close()


def exercise(root, binary, supervisor, git):
    cfg = dict(projects_dir="projects", runner_id="restore", bot="pi", task_closed=True,
               token="synthetic", repos=dict(pi="projects/repos/local"), synthetic_worktree_links={})
    links = cfg["synthetic_worktree_links"]
    settings = root / "runner.json"
    command = [sys.executable, supervisor, "--root", root, "--binary", binary]
    repo = root / cfg["repos"]["pi"]
    parent = root / "projects/tasks/restore"
    holder = parent / ".left-behind"
    inodes = {}

    def invoke(key, op, ok=True):
        settings.write_text(json.dumps(dict(cfg, task=key, worktrees=dict(pi=links[key]))))
        result = subprocess.run(command + ["worktree", op, "pi"], text=True, capture_output=True, timeout=10)
        assert result.returncode == (0 if ok else 1), (key, op, result.returncode)
        if ok:
            return json.loads(result.stdout.splitlines()[-1])

    def occupied(key, name):
        links[key] = dict(task_id=key, bot="pi", repo="pi", path=f"tasks/restore/{name}",
                          link_id=key, branch=f"task/restore/{key}", keep_obstruction=True)
        assert invoke(key, "add")["checkout_state"] == "ready"
        assert invoke(key, "remove")["state"] == "removed"
        folder = parent / name
        folder.mkdir(parents=True)
        (folder / "file").write_bytes(key.encode() + b"\0\xff")
        (folder / ".rattle-preserve").write_text(key)
        inodes[key] = folder.stat().st_ino
        return folder

    first = occupied("first", "prefix" * 8 + "-a")
    registered = root / "projects/competing"
    git(repo, "worktree", "add", "-q", str(registered), links["first"]["branch"])
    invoke("first", "restore", False)
    assert first.stat().st_ino == inodes["first"] and not holder.exists()
    git(repo, "worktree", "remove", "--", str(registered))
    (first / ".rattle-preserve").write_text("unrelated")
    invoke("first", "restore", False)
    (first / ".rattle-preserve").write_text("first")
    (first / ".git").write_text("unrelated")
    invoke("first", "restore", False)
    (first / ".git").unlink()
    (first / "link").symlink_to(repo)
    invoke("first", "restore", False)
    (first / "link").unlink()
    holder.symlink_to(repo)
    invoke("first", "restore", False)
    holder.unlink()
    assert first.stat().st_ino == inodes["first"]

    holder.mkdir()
    prior = holder / "earlier"
    prior.mkdir()
    (prior / "file").write_text("keep")
    interrupt(root, binary)
    assert not first.exists()
    marker = root / "projects/.rattle-worktrees/5-first-2-pi.json"
    recorded = json.loads(marker.read_text())
    assert recorded["checkout_state"] == "initializing"
    note = recorded["restore_source"]
    kept = parent / note.removeprefix("Kept earlier files in ")
    assert kept.stat().st_ino == inodes["first"]
    label, stamp = kept.parent.name.rsplit("-", 1)
    assert len(label) == 40 and len(stamp) == 16
    # Model the smaller window between rename and the final marker save.
    intent = dict(recorded, checkout_state="removed", state="removed",
                  retention_identity=f"{kept.stat().st_dev}-{kept.stat().st_ino}",
                  retention_slot=f"{label}-２０２６１２２８T００００００Z")
    del intent["restore_source"]
    marker.write_text(json.dumps(intent))
    invoke("first", "restore", False)
    assert not first.exists() and kept.stat().st_ino == inodes["first"]
    intent["retention_slot"] = kept.parent.name
    marker.write_text(json.dumps(intent))

    occupied("second", "prefix" * 8 + "-b")
    occupied("similar", label)
    occupied("separator", "abc;draft")
    cached = occupied("cache", "node_modules/build-product")
    invoke("cache", "restore", False)
    assert cached.stat().st_ino == inodes["cache"]
    del links["cache"]

    with ThreadingHTTPServer(("127.0.0.1", 0), Restore) as hub:
        hub.links, hub.latest, hub.ready = links, [], threading.Event()
        cfg.update(url=f"http://127.0.0.1:{hub.server_port}", task_closed=False)
        settings.write_text(json.dumps(cfg))
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen(command + ["run"], stdout=subprocess.DEVNULL)
        try:
            assert hub.ready.wait(18), (runner.poll(), hub.latest)
            assert all("restore_source" not in r for r in hub.latest)
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    labels = set()
    for key, spec in links.items():
        result = invoke(key, "inspect")
        assert result["state"] == "present" and result["branch"] == spec["branch"]
        assert result["dirty_files"] == 0
        source = result["restore_source"]
        assert source.startswith("Kept earlier files in .left-behind/") and len(source) <= 100 and ";" not in source
        files = parent / source.removeprefix("Kept earlier files in ")
        assert files.stat().st_ino == inodes[key] and (files / "file").read_bytes() == key.encode() + b"\0\xff"
        labels.add(files.parent.name.rsplit("-", 1)[0])
        if key == "first":
            assert source == note
    assert len(labels) == len(links) and (prior / "file").read_text() == "keep"
    print("worktree preflight, marked preservation, interrupted restore and loopback recovery passed")
