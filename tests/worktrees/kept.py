"""Recover marked local files through real loopback maintenance actions."""
from http.server import ThreadingHTTPServer
import json
import os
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


OCCUPIED = "Restore path already exists and is not a worktree: "


def interrupt(root, binary, compete=None):
    """Pause after the move, before Git receives its add request.

    Stop the runner there, or let a competing change make the real add fail.
    """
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
                if compete:
                    compete()
                    reply = host.action(request)
                    assert "error" in reply
                    runner.stdin.write(json.dumps(reply) + "\n")
                    runner.stdin.flush()
                    assert runner.wait(timeout=5) == 1
                    return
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
    inodes, tips = {}, {}

    def configure(key):
        settings.write_text(json.dumps(dict(cfg, task=key, worktrees=dict(pi=links[key]))))

    def invoke(key, op, ok=True):
        configure(key)
        result = subprocess.run(command + ["worktree", op, "pi"], text=True, capture_output=True, timeout=10)
        assert result.returncode == (0 if ok else 1), (key, op, result.returncode)
        if ok:
            return json.loads(result.stdout.splitlines()[-1])
        return result.stderr

    def slots():
        return sorted(p.name for p in holder.iterdir())

    def occupied(key, name):
        links[key] = dict(task_id=key, bot="pi", repo="pi", path=f"tasks/restore/{name}",
                          link_id=key, branch=f"task/restore/{key}", keep_obstruction=True)
        assert invoke(key, "add")["checkout_state"] == "ready"
        assert invoke(key, "remove")["state"] == "removed"
        # A restore must return to the task's own commit, not the base head.
        tips[key] = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", key)
        git(repo, "update-ref", "refs/heads/" + links[key]["branch"], tips[key])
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
    assert OCCUPIED + "it holds Git metadata" in invoke("first", "restore", False)
    assert (first / ".git").read_text() == "unrelated"
    (first / ".git").unlink()
    (first / "link").symlink_to(repo)
    invoke("first", "restore", False)
    (first / "link").unlink()
    holder.symlink_to(repo)
    invoke("first", "restore", False)
    holder.unlink()
    holder.write_text("not a folder")
    assert OCCUPIED + ".left-behind is not a folder" in invoke("first", "restore", False)
    assert holder.read_text() == "not a folder"
    assert (first / "file").read_bytes() == b"first\0\xff" and not (first / ".git").exists()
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

    # Neither a link, a file nor somebody's own clone is ever moved.
    elsewhere = parent / "elsewhere"
    linked = occupied("linked", "linked")
    before = slots()
    linked.rename(elsewhere)
    linked.symlink_to(elsewhere)
    invoke("linked", "restore", False)
    assert linked.is_symlink() and linked.readlink() == elsewhere
    assert elsewhere.stat().st_ino == inodes["linked"]
    assert (elsewhere / "file").read_bytes() == b"linked\0\xff"
    linked.unlink()
    linked.write_text("a file\n")
    assert OCCUPIED + "it is not a folder" in invoke("linked", "restore", False)
    assert linked.read_text() == "a file\n" and slots() == before
    linked.unlink()
    elsewhere.rename(linked)

    cloned = occupied("cloned", "cloned")
    cloned.rename(elsewhere)
    git(parent, "clone", "-q", "--no-local", "--", str(repo), str(cloned))
    (cloned / "unsaved.txt").write_text("work\n")
    (cloned / ".rattle-preserve").write_text("cloned")
    inode, head = cloned.stat().st_ino, git(cloned, "rev-parse", "HEAD")
    assert OCCUPIED + "it holds Git metadata" in invoke("cloned", "restore", False)
    assert cloned.stat().st_ino == inode and git(cloned, "rev-parse", "HEAD") == head
    assert (cloned / "unsaved.txt").read_text() == "work\n" and slots() == before
    cloned.rename(parent / "own-clone")
    elsewhere.rename(cloned)

    # Installed modules move with the folder. Other generated names, links and
    # Git data below them are still refused.
    modules = occupied("modules", "modules")
    contents = {"run.log": b"turn 1\n\0binary\1tail", "node_modules/left/index.js": b"x",
                "web/node_modules/pad/index.js": b"y"}
    for name, data in contents.items():
        (modules / name).parent.mkdir(parents=True, exist_ok=True)
        (modules / name).write_bytes(data)
    extra = modules / "node_modules/left/dist"
    extra.mkdir()
    invoke("modules", "restore", False)
    extra.rmdir()
    extra = modules / "node_modules/left/link"
    extra.symlink_to(repo)
    invoke("modules", "restore", False)
    extra.unlink()
    extra = modules / "web/node_modules/pad/.git"
    extra.write_text(f"gitdir: {root}/projects/gone/worktree\n")
    invoke("modules", "restore", False)
    extra.unlink()
    extra = modules / "docs"
    extra.mkdir()
    (extra / "node_modules").write_text("not a folder")
    invoke("modules", "restore", False)
    (extra / "node_modules").unlink()
    extra.rmdir()
    assert modules.stat().st_ino == inodes["modules"] and slots() == before

    # A broken pointer moves only if its target is provably gone from this
    # root. Every other pointer leaves the folder exactly as it was.
    severed = occupied("severed", "severed")
    (severed / "src").mkdir()
    (severed / "src/edited.rs").write_text("fn unsaved() {}\n")
    pointer = severed / ".git"
    broken = f"gitdir: {root}/projects/gone/worktree\n"
    alias = root / "projects/alias"
    alias.symlink_to(root / "projects/missing")
    plain = root / "projects/plain"
    plain.write_text("a file")
    closed = root / "projects/closed"
    closed.mkdir(mode=0o000)
    unsafe = ["", "gitdir: \n", "gitdir: /nonexistent/worktree\n", "gitdir: ../gone/worktree\n",
              f"gitdir: {root}-other/gone\n", f"gitdir: {root}/projects/../gone\n",
              f"gitdir: {root}/projects//gone\n", f"gitdir: {root}/projects/gone/\n",
              f"gitdir:  {root}/projects/gone\n", f"gitdir: {root}/projects/gone \n",
              f"gitdir: {root}/projects/gone\r\n", broken + "\n", broken + "more\n",
              f"gitdir: {root}/projects/tasks\n", f"gitdir: {alias}/worktree\n", f"gitdir: {alias}\n",
              f"gitdir: {plain}/worktree\n", f"gitdir: {repo}/.git/worktrees/severed\n"]
    # Root ignores directory modes, so only an ordinary user sees this denial.
    if os.geteuid():
        unsafe.append(f"gitdir: {closed}/worktree\n")
    for text in unsafe:
        pointer.write_bytes(text.encode())
        assert OCCUPIED + "it holds Git metadata" in invoke("severed", "restore", False), text
        assert pointer.read_bytes() == text.encode() and severed.stat().st_ino == inodes["severed"]
        assert slots() == before
    pointer.unlink()
    target = root / "projects/pointer"
    target.write_text(broken)
    for link in (pointer.symlink_to, pointer.hardlink_to):
        link(target)
        invoke("severed", "restore", False)
        pointer.unlink()
    assert target.read_text() == broken and slots() == before
    for item in (alias, plain, target):
        item.unlink()
    closed.rmdir()
    pointer.write_text(broken)

    # The branch becomes checked out elsewhere after the move, so Git's real
    # add fails. Later tries must name the same folder and never move again.
    delayed = occupied("delayed", "delayed")
    configure("delayed")
    interrupt(root, binary, lambda: git(repo, "worktree", "add", "-q", str(registered),
                                        links["delayed"]["branch"]))
    added = set(slots()) - set(before)
    assert len(added) == 1 and not delayed.exists()
    moved = holder / added.pop() / "files"
    assert moved.stat().st_ino == inodes["delayed"]
    invoke("delayed", "restore", False)
    assert not delayed.exists() and moved.stat().st_ino == inodes["delayed"]
    git(repo, "worktree", "remove", "--", str(registered))
    after = slots()
    made = invoke("delayed", "restore")
    assert made["restore_source"] == f"Kept earlier files in {moved.relative_to(parent)}"
    # The hub may not have recorded that success and can send it again.
    inode = delayed.stat().st_ino
    again = invoke("delayed", "restore")
    assert again["restore_source"] == made["restore_source"] and again["head"] == tips["delayed"]
    assert delayed.stat().st_ino == inode and slots() == after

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
    labels, places = set(), {}
    for key, spec in links.items():
        result = invoke(key, "inspect")
        assert result["state"] == "present" and result["branch"] == spec["branch"]
        assert result["dirty_files"] == 0
        tree = root / "projects" / spec["path"]
        assert result["head"] == git(tree, "rev-parse", "HEAD") == tips[key]
        assert git(tree, "symbolic-ref", "--short", "HEAD") == spec["branch"]
        source = result["restore_source"]
        assert source.startswith("Kept earlier files in .left-behind/") and len(source) <= 100 and ";" not in source
        files = parent / source.removeprefix("Kept earlier files in ")
        assert files.stat().st_ino == inodes[key] and (files / "file").read_bytes() == key.encode() + b"\0\xff"
        places[key] = files
        labels.add(files.parent.name.rsplit("-", 1)[0])
        if key == "first":
            assert source == note
    for name, data in contents.items():
        assert (places["modules"] / name).read_bytes() == data
    assert (places["severed"] / ".git").read_text() == broken
    assert (places["severed"] / "src/edited.rs").read_text() == "fn unsaved() {}\n"
    assert len(labels) == len(links) and (prior / "file").read_text() == "keep"
    print("worktree preflight, marked preservation, refused paths, failed and interrupted restores and loopback recovery passed")
