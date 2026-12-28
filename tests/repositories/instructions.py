"""Instruction link and backup checks in generated Git repositories only."""
import hashlib
import os

RULES = b"generated local instructions\n"


def exercise(root, work, create, git, fixture):
    def setup(key, leaf="AGENTS.md", target="CLAUDE.md"):
        source = work / "sources" / key
        create(source)
        (source / target).write_bytes(RULES)
        (source / leaf).symlink_to(target)
        git(source, "add", "--", leaf, target)
        git(source, "commit", "-qm", "instructions")
        spec = dict(full_name="demo/" + key, source=key, repair_instructions=True)

        def sync(ok=True):
            result = fixture(root, op="sync", repositories=[spec], now=500, force=True)
            row, = [r for r in result["rows"] if r["full_name"] == spec["full_name"]]
            assert row["state"] == ("ready" if ok else "failed"), (key, row.get("error"))
            return row.get("error", "")

        sync()
        base = work / "bases" / ("demo__" + key)
        assert (base / leaf).is_symlink()
        return source, base / leaf, base / ".git/tico-instruction-backups", sync

    def flatten(path, content):
        path.unlink()
        path.write_bytes(content)

    def change(writer):
        writer.seek(0)
        writer.write(b"late synthetic edit")
        writer.truncate()
        writer.flush()

    # A sync must retain the flattened inode while restoring the Git link.
    source, path, saved, sync = setup("normal")
    flatten(path, RULES)
    with path.open("r+b") as writer:
        sync()
        backup, = saved.iterdir()
        assert backup.name.endswith("-sha256-" + hashlib.sha256(RULES).hexdigest())
        assert backup.stat().st_ino == os.fstat(writer.fileno()).st_ino
        assert path.is_symlink() and path.read_bytes() == RULES
        assert not git(path.parent, "status", "--porcelain")
        (source / "CLAUDE.md").write_bytes(b"new revision\n")
        git(source, "commit", "-qam", "change instructions")
        sync()
        assert path.read_bytes() == b"new revision\n"
        git(source, "rm", "-q", "--", "AGENTS.md", "CLAUDE.md")
        git(source, "commit", "-qm", "remove instructions")
        sync()
        assert not path.is_symlink() and not path.exists()
        sync()
        change(writer)
    assert backup.name in sync(False)
    assert backup.read_bytes() == b"late synthetic edit"

    # Legacy backups acquire a digest by rename, preserving open writers.
    _, path, saved, sync = setup("legacy")
    saved.mkdir()
    legacy = saved / "AGENTS.md.tico-backup-1"
    legacy.write_bytes(RULES)
    with legacy.open("r+b") as writer:
        sync()
        archived, = saved.iterdir()
        assert not legacy.exists() and "-sha256-" in archived.name
        assert archived.stat().st_ino == os.fstat(writer.fileno()).st_ino
        change(writer)
    assert archived.name in sync(False) and path.read_bytes() == RULES

    # A literal target left by a flattened checkout can be linked again,
    # but its differing content still needs a visible review warning.
    _, path, saved, sync = setup("literal")
    flatten(path, b"CLAUDE.md")
    note = sync(False)
    different, = saved.iterdir()
    assert different.read_bytes() == b"CLAUDE.md" and different.name in note
    assert path.is_symlink() and path.read_bytes() == RULES
    assert different.name in sync(False)

    _, path, saved, sync = setup("edited", "CLAUDE.md", "AGENTS.md")
    flatten(path, b"my local change")
    assert path.name in sync(False) and path.read_bytes() == b"my local change"
    assert not saved.exists() and not path.is_symlink()
    path.write_bytes(RULES)
    git(path.parent, "add", "--", path.name)
    assert "Staged" in sync(False)
    assert not path.is_symlink() and not saved.exists()

    _, path, saved, sync = setup("bounded")
    flatten(path, b"z" * 262145)
    sync(False)
    assert not saved.exists() and path.stat().st_size == 262145
    path.unlink()
    os.mkfifo(path)
    sync(False)
    assert path.is_fifo() and not saved.exists()
