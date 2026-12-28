"""Managed turn history decisions at the pinned gittests.rs:4233 boundary."""
from pathlib import Path
import sys

from freshness import Fixture, git, wait


def exercise(binary):
    expected = dict(tracking="current", local="local", detached="skipped", unborn="skipped",
                    ahead="current", gone="local")
    repos = {bot: "projects/bot-" + bot for bot in expected}
    with Fixture(binary, "history", list(expected), "pi", repos=repos, synthetic_history=True) as f:
        seed = f.seed("seed")
        peer = f.root / "peer.git"
        git(f.root, "seed", "init", "-q", "--bare", "-b", "main", str(peer))
        git(f.root, "seed", "push", "-q", str(peer), "HEAD:refs/heads/main")
        for bot in expected:
            tree = f.root / repos[bot]
            if bot == "unborn":
                git(f.root, "seed", "init", "-q", "-b", "main", str(tree))
            else:
                git(f.root, "seed", "clone", "-q", "--no-local", "--", str(peer), str(tree))
        git(f.root, "bot-local", "switch", "-q", "--no-track", "-c", "local")
        git(f.root, "bot-detached", "checkout", "-q", "--detach", "main")
        git(f.root, "bot-gone", "update-ref", "-d", "refs/remotes/origin/main")
        ahead = f.commit("bot-ahead", "local.md")
        assert ahead != seed and f.revision("bot-ahead", "@{u}") == seed
        assert f.revision("bot-local") == f.revision("bot-tracking") == seed

        def refs(folder):
            return git(f.root, folder, "for-each-ref", "--format=%(refname) %(objectname)")

        def snapshot():
            return {bot: (refs(f.root / name), (f.root / name / ".git/HEAD").read_bytes(),
                          (f.root / name / ".git/config").read_bytes()) for bot, name in repos.items()}

        initial = snapshot()
        remote = refs(peer)
        assert remote.strip() == "refs/heads/main " + seed
        f.start()
        wait(lambda: f.hub.bots, lambda: f.proc.poll())
        for bot, state in expected.items():
            # No commit means the normal managed checkout cannot be captured.
            outcome = "failed" if bot == "unborn" else "completed"
            f.turn(bot, bot, bot, {"history_" + state}, outcome=outcome)
        assert snapshot() == initial and refs(peer) == remote
        assert f.revision("bot-ahead") == ahead
        assert (f.root / repos["ahead"] / "local.md").read_bytes() == b"local.md\n"
    print("managed initial history, tracking, same-tip local, detached, unborn, ahead and gone passed")


if __name__ == "__main__":
    assert __debug__
    exercise(Path(sys.argv[1]).resolve(strict=True))
