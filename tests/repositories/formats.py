"""A failed local format check must leave a generated checkout recoverable."""


def exercise(root, work, create, git, fixture):
    source = work / "sources/format"
    create(source)
    spec = dict(full_name="demo/format", source="format")
    base = work / "bases/demo__format"

    def sync():
        result = fixture(root, op="sync", now=1, repositories=[spec], force=True)
        return result["rows"][0]

    assert sync()["state"] == "ready"
    admin = base / ".git"
    config = admin / "config"
    original = config.read_bytes()
    other = work / "linked-copy"
    git(base, "worktree", "add", "-q", "-b", "linked-draft", str(other))
    (other / "draft").write_text("synthetic draft")
    git(base, "switch", "-qc", "unpublished")
    data = base / "data.txt"
    data.write_text("committed")
    git(base, "commit", "-qam", "local only")
    data.write_text("stashed")
    git(base, "stash", "push", "-q")
    data.write_text("in the index")
    git(base, "add", "--", "data.txt")
    data.write_text("working copy")
    (base / "loose").write_text("other text")
    refs = git(base, "show-ref")
    index = (admin / "index").read_bytes()

    def unchanged(expected):
        assert config.read_bytes() == expected and (admin / "index").read_bytes() == index
        assert (other / "draft").read_text() == "synthetic draft"
        assert data.read_text() == "working copy" and (base / "loose").read_text() == "other text"

    lock = admin / "config.lock"
    lock.write_bytes(b"another writer")
    assert "lock" in sync()["error"] and lock.read_bytes() == b"another writer"
    unchanged(original)
    lock.unlink()
    for malformed in (
        b"[broken\n",
        b"[core]\nrepositoryformatversion = 2\n",
        b"[core]\nrepositoryformatversion = 1\n[extensions]\nobjectFormat = other\n",
        b"[core]\nrepositoryformatversion = 1\n[extensions]\nrefStorage = other\n",
        b"[core]\nrepositoryformatversion = 1\n[include]\npath = not-read\n",
        original + b"\n[core]\nrepositoryformatversion = 1\n",
    ):
        config.write_bytes(malformed)
        assert "configuration" in sync()["error"]
        unchanged(malformed)
        assert not lock.exists()
    config.write_bytes(original)
    assert git(base, "show-ref") == refs and git(base, "show", ":data.txt") == "in the index"
    assert git(base, "show", "stash:data.txt") == "stashed"
    assert git(other, "branch", "--show-current") == "linked-draft"
