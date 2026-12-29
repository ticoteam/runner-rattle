"""Instruction recovery stays inside generated repositories and their local mirrors."""


def exercise(root, work, create, git, fixture):
    source = work / "sources/rules"
    create(source)
    spec = dict(full_name="demo/rules", source="rules")

    def sync(at, expected, force=False):
        answer = fixture(root, op="sync", now=at, force=force, repositories=[spec])
        row, = answer["rows"]
        assert row["state"] == expected, (at, row.get("error"))
        return answer

    def add_rules():
        (source / "AGENT.md").write_text("instructions")
        git(source, "add", "--", "AGENT.md")
        git(source, "commit", "-qm", "restore instructions")
        return git(source, "rev-parse", "HEAD")

    add_rules()
    sync(100, "ready")
    base = work / "bases/demo__rules"
    inode = base.stat().st_ino
    git(source, "rm", "-q", "--", "AGENT.md")
    git(source, "commit", "-qm", "temporary loss")
    sync(1000, "ready")
    assert not (base / "AGENT.md").exists()
    missing = git(base, "rev-parse", "HEAD")
    spec["require_instructions"] = True
    failure = sync(1001, "failed")
    assert "instructions" in failure["rows"][0]["error"]
    restored = add_rules()
    assert "selected" not in sync(1300, "failed")
    assert git(base, "rev-parse", "HEAD") == missing
    sync(1301, "ready")
    assert base.stat().st_ino == inode and git(base, "rev-parse", "HEAD") == restored
    assert (base / "AGENT.md").read_text() == "instructions" and not git(base, "status", "--porcelain")

    # A file ignored only by the managed base must block a fast-forward
    # that would start tracking that name.
    (base / ".git/info/exclude").write_text("notes.txt\n")
    (base / "notes.txt").write_text("private draft")
    (source / "notes.txt").write_text("incoming")
    git(source, "add", "--", "notes.txt")
    git(source, "commit", "-qm", "start tracking notes")
    assert "local changes" in sync(2201, "failed")["rows"][0]["error"]
    assert git(base, "rev-parse", "HEAD") == restored and (base / "notes.txt").read_text() == "private draft"
    (base / "notes.txt").rename(work / "held-notes")
    sync(2202, "ready", True)
    assert (base / "notes.txt").read_text() == "incoming"

    # A local missing-file commit and a linked task with a private commit
    # must both survive regardless of which side currently has instructions.
    git(base, "rm", "-q", "--", "AGENT.md")
    git(base, "commit", "-qm", "local deletion")
    local = git(base, "rev-parse", "HEAD")
    assert "revision" in sync(3102, "failed")["rows"][0]["error"]
    linked = work / "linked-task"
    git(base, "worktree", "add", "-q", "-b", "task", "--", str(linked), "HEAD")
    (linked / "task.txt").write_text("task work")
    git(linked, "add", "--", "task.txt")
    git(linked, "commit", "-qm", "task work")
    task_head = git(linked, "rev-parse", "HEAD")
    git(source, "rm", "-q", "--", "AGENT.md")
    git(source, "commit", "-qm", "missing from source")
    assert "instructions" in sync(3103, "failed", True)["rows"][0]["error"]
    add_rules()
    assert "revision" in sync(3104, "failed", True)["rows"][0]["error"]
    assert base.stat().st_ino == inode and git(base, "rev-parse", "HEAD") == local
    assert not (base / "AGENT.md").exists() and (work / "held-notes").read_text() == "private draft"
    assert git(linked, "rev-parse", "HEAD") == task_head and (linked / "task.txt").read_text() == "task work"
    assert git(base, "worktree", "list", "--porcelain").count("worktree ") == 2
    assert list((work / "bases").iterdir()) == [base]
    print("managed instructions fast-forward, cached refusal, ignored collision and linked task retained")
