"""Bounded, single-user checkout file tests in an empty generated root."""
import json
import os
import subprocess


def exercise(root, work, binary):
    bot = work / "bot"
    leaf = bot / "AGENTS.md"
    marker = bot / ".git"
    reference = work / "other.txt"
    reference.write_text("keep")

    def call(action, value="", reject=False):
        request = dict(op="files", action=action, text=value)
        (root / "repository-fixture.json").write_text(json.dumps(request))
        result = subprocess.run([binary, "--repositories-git"], cwd=root,
                                env=dict(HOME=str(root), PATH="/usr/bin:/bin", TICO_SYNTHETIC="1"),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=5, check=True)
        reply = json.loads(result.stdout)
        assert ("error" in reply) == reject, action
        return reply

    call("bot-write", "first")
    assert not call("checkout")["checkout"]
    marker.write_text("gitdir: ../metadata/worktrees/fixture\n")
    assert call("checkout")["checkout"]
    marker.unlink()
    marker.mkdir()
    assert call("checkout")["checkout"]
    marker.rmdir()
    marker.symlink_to(work)
    assert not call("checkout")["checkout"]
    marker.unlink()

    call("bot-remove")
    assert call("bot-read") == {"text": None}
    leaf.symlink_to(reference)
    assert call("bot-read") == {"text": None}
    call("read", reject=True)
    call("write", "bad", reject=True)
    call("bot-write", "mine\n")
    assert not leaf.is_symlink() and call("bot-read")["text"] == "mine\n"
    assert reference.read_text() == "keep"
    call("bot-remove")
    leaf.symlink_to(reference)
    call("bot-remove")
    assert not leaf.is_symlink() and reference.read_text() == "keep"
    call("bot-remove")

    os.link(reference, leaf)
    for action in ("read", "write", "fresh", "bot-read", "bot-write", "bot-remove"):
        call(action, "bad", reject=True)
    assert reference.read_text() == "keep"
    leaf.unlink()
    os.mkfifo(leaf)
    # Keep the FIFO open with no bytes available. An accidental ordinary
    # read would block until the subprocess deadline.
    holder = os.open(leaf, os.O_RDWR | os.O_NONBLOCK)
    try:
        for action in ("read", "write", "fresh", "bot-read", "bot-write"):
            call(action, "bad", reject=True)
        assert leaf.is_fifo()
    finally:
        os.close(holder)
    leaf.unlink()

    leaf.write_text("x" * 4097)
    call("read", reject=True)
    call("write", "bad", reject=True)
    assert leaf.stat().st_size == 4097
    with leaf.open("wb") as stream:
        stream.truncate(1024 * 1024 + 1)
    call("bot-read", reject=True)
    call("bot-write", "bad", reject=True)
    assert leaf.stat().st_size == 1024 * 1024 + 1
    leaf.write_bytes(b"\xff")
    call("bot-read", reject=True)
    leaf.unlink()
    call("fresh", "é" * 2048)
    assert call("read")["text"] == "é" * 2048
    call("fresh", "bad", reject=True)
    call("write", "é" * 2049, reject=True)
    with leaf.open() as old:
        call("write", "new")
        assert old.read() == "é" * 2048
        assert call("read")["text"] == "new"
    leaf.unlink()
    leaf.mkdir()
    call("bot-write", "bad", reject=True)
    call("bot-remove", reject=True)
    leaf.rmdir()
    bot.rmdir()
    bot.symlink_to(work)
    for action in ("read", "write", "bot-write", "bot-remove"):
        call(action, "bad", reject=True)
    assert not (work / "AGENTS.md").exists()
