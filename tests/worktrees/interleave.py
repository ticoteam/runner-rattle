"""Interleave an editor only inside explicitly generated worktree fixtures."""
import os
from pathlib import Path
import sys
import time

source = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(source))
import supervisor

assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
original = supervisor.Processes.action


def edit(folder):
    file = folder / "tracked"
    before = file.stat()
    assert file.read_bytes() == b"seed\n"
    file.write_bytes(b"work\n")
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (file.stat().st_size, file.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)


def interrupt_at(host, stage):
    if not (host.root / f"pause-{stage}").is_file():
        return
    (host.root / f"reached-{stage}").touch()
    deadline = time.monotonic() + 10
    while host.caller.poll() is None:
        assert time.monotonic() < deadline
        time.sleep(.01)


def during(self, request):
    if request["op"] != "git":
        return original(self, request)
    args = request["args"]
    cwd = self.root / request["cwd"]
    tasks = self.root / "projects/tasks/release"
    if args[:3] == ["hash-object", "--no-filters", "--"] and cwd == tasks / "closing":
        assert supervisor.registered_task(self.root, cwd, args, request["worktree_marker"])
        for alter in (["hash-object", "-w", "--", "tracked"], args[:3] + ["../tracked"],
                      args[:3] + [".git"]):
            assert not supervisor.registered_task(self.root, cwd, alter, request["worktree_marker"])
        edit(cwd)
        (self.root / "injected-closed").touch()
    if args[:3] == ["worktree", "move", "--"]:
        src, dest = [(cwd / name).resolve() for name in args[3:]]
        marker = request["worktree_marker"]
        assert supervisor.registered_task(self.root, cwd, args, marker)
        assert not supervisor.registered_task(self.root, cwd, args[:-1] + ["elsewhere"], marker)
        if src in (tasks / "late", tasks / "blocked"):
            edit(src)
            (self.root / f"injected-{src.name}").touch()
        if src == tasks / "clean":
            interrupt_at(self, "before")
            if self.caller.poll() is not None:
                return dict(error="interrupted synthetic move")
        answer = original(self, request)
        if src == tasks / "clean" and "error" not in answer:
            assert dest.is_dir() and not src.exists()
            interrupt_at(self, "after")
        if src == tasks / "blocked" and "error" not in answer:
            assert dest.is_dir() and not src.exists()
            src.mkdir()
            (src / "other").write_text("new occupant")
        return answer
    return original(self, request)


supervisor.Processes.action = during
sys.exit(supervisor.main())
