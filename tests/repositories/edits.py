"""Keep synthetic editor changes across refreshes and retirement attempts."""
import os
from gitrun import observed


def exercise(root, work, create, commit, git, fixture, binary):
    source = work / "sources/guard"
    create(source)
    base = work / "bases/team__guard"
    req = dict(op="sync", now=5, force=True, repositories=[dict(full_name="team/guard", source="guard")])
    assert fixture(root, **req)["rows"][0]["state"] == "ready"
    previous = git(base, "rev-parse", "HEAD")
    marker = base / ".git/tico-managed"
    proof = marker.read_bytes()
    path = base / "data.txt"
    commit(source, "second")
    for hidden in ("assume-unchanged", "skip-worktree"):
        git(base, "update-index", "--" + hidden, "--", "data.txt")
        path.write_text("draft")
        assert not git(base, "status", "--porcelain")
        row = fixture(root, **req)["rows"][0]
        assert row["state"] == "failed" and row["error"] == "checkout has hidden index entries"
        assert marker.read_bytes() == proof and path.read_text() == "draft"
        path.write_text("first")
        git(base, "update-index", "--no-" + hidden, "--", "data.txt")

    def interrupt(request, occurrence):
        checks = []

        def before(op):
            if op.get("cwd") != "repository-fixture/bases/team__guard":
                return
            if op.get("args", [])[:3] != ["hash-object", "--no-filters", "--"]:
                return
            checks.append(op["args"][3:])
            if len(checks) == occurrence:
                old = path.stat()
                path.write_text("draft")
                os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
                assert path.stat().st_size == old.st_size and path.stat().st_mtime_ns == old.st_mtime_ns

        row = observed(root, binary, request, lambda op, env: None, before)
        assert checks == [["data.txt"]] * occurrence and "modified tracked files" in row["error"], row
        assert marker.read_bytes() == proof and path.read_text() == "draft"
        assert git(base, "rev-parse", "HEAD") == previous
        assert not (work / "retained/team__guard").exists()
        path.write_text("first")

    interrupt(req, 2)
    assert fixture(root, op="sync", now=6, repositories=[])["rows"][0]["state"] == "failed"
    interrupt(dict(op="sync", now=6 + 30 * 86400, repositories=[]), 1)
    assert fixture(root, **req)["rows"][0]["state"] == "ready"
    assert path.read_text() == "second"
