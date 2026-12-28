"""Schedule a late edit and lock inside generated Git fixtures."""
from pathlib import Path
import json
import os
import sys

source = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(source))
import supervisor

assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
real_action = supervisor.Processes.action
cases = {f"disk-fixture/workspace/bot-{name}.data/repo": name
         for name in ("late", "editing", "stale")}
changed = {name: 0 for name in cases}
tracked_ids = {}
verbs = ("rev-parse", "ls-files", "status", "for-each-ref", "remote", "rev-list", "hash-object")
status = ["status", "--porcelain", "-z", "--untracked-files=all", "--ignore-submodules=none"]


def record(root, path, name):
    with (root / "trace.jsonl").open("a") as trace:
        trace.write(json.dumps([cases[path], name]) + "\n")


def state(answer):
    return {"": "clean", " M tracked\0": "edited"}.get(answer.get("text"), "unexpected")


def observe(root, path, args, answer):
    name = args[0] if args[0] in verbs else "other"
    if "error" in answer:
        name += "-error"
    elif name == "status":
        name += "-" + state(answer)
    elif args == ["ls-files", "--stage", "-z"]:
        name += "-stage"
        for line in answer["text"].split("\0"):
            if line.endswith("\ttracked"):
                tracked_ids[path] = line.split(" ")[1]
    elif name == "hash-object" and "tracked" in args[3:]:
        actual = answer["text"].splitlines()[args[3:].index("tracked")]
        name += "-match" if tracked_ids[path] == actual else "-changed"
    elif name == "ls-files":
        name += "-ignored" if "--ignored" in args else "-flags"
    record(root, path, name)


def boundaries(root, repo):
    prefix = ["hash-object", "--no-filters", "--"]
    assert supervisor.disk_blobs(root, repo, prefix + ["tracked"])
    assert not supervisor.disk_blobs(root, root, prefix + ["tracked"])
    for args in [prefix, ["hash-object", "-w", "--", "tracked"],
                 ["hash-object", "--", "tracked"], prefix + ["tracked"] * 65,
                 prefix + ["../tracked"], prefix + [".git/config"], prefix + ["./tracked"]]:
        assert not supervisor.disk_blobs(root, repo, args)


def during(self, request):
    answer = real_action(self, request)
    path = request.get("cwd")
    if path not in cases or request["op"] != "git":
        return answer
    args = request["args"]
    observe(self.root, path, args, answer)
    if args[0] == "rev-list" and answer.get("text", "").strip() == "0":
        changed[path] += 1
        if changed[path] == 2 and cases[path] != "stale":
            # After both passes have checked history, before the second
            # pass sees the contents. Keep sizes and mtimes unchanged.
            repo = self.root / path
            if cases[path] == "late":
                (repo / ".git" / "index.lock").touch()
                record(self.root, path, "insert-lock")
            else:
                boundaries(self.root, repo)
                tracked = repo / "tracked"
                before = tracked.stat()
                assert tracked.read_text() == "{}"
                tracked.write_text("!!")
                os.utime(tracked, ns=(before.st_atime_ns, before.st_mtime_ns))
                assert tracked.stat().st_mtime_ns == before.st_mtime_ns
                record(self.root, path, "overwrite")
                probe = real_action(self, dict(op="git", cwd=path, args=status))
                record(self.root, path, "probe-" + state(probe))
    return answer


supervisor.Processes.action = during
sys.exit(supervisor.main())
