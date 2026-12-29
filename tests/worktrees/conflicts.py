"""Hold a real merge open and compare every stage and checkout byte after cleanup requests."""
from pathlib import Path


def exercise(root, config, git, call):
    repo = root / "projects/repos/sides"
    repo.mkdir()
    config.update(task="conflict", task_closed=True, task_busy=False, synthetic_files=False,
                  repos={"bot": "projects/repos/sides"}, worktrees={"bot": {}})
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")

    def commit(cwd, message):
        git(cwd, "add", "-A")
        git(cwd, "commit", "-qm", message)

    names = ["one", "two", "three", "lines", "odd", "x[1].txt", "x1.txt"]
    for name in [*names, "missing", "other", "clean"]:
        (repo / name).write_bytes(b"seed\n")
    (repo / "missing").write_bytes(b"original deleted path\n")
    commit(repo, "seed")
    tree = root / call("add", "bot")["workspace_path"]
    for folder, text in [(tree, b"task"), (repo, b"main")]:
        for name in names:
            (folder / name).write_bytes(text + (b"\xff\n" if name == "odd" else b"\n"))
    (tree / "missing").write_bytes(b"modified\n")
    (repo / "missing").unlink()
    (repo / "clean").write_bytes(b"merged\n")
    (repo / "copy").write_bytes(b"seed\n")
    commit(tree, "task")
    commit(repo, "main")
    git(tree, "merge", "--no-edit", "main", code=1)
    admin = Path(git(tree, "rev-parse", "--absolute-git-dir").decode().strip())
    assert admin.is_relative_to(repo / ".git/worktrees")
    assert (admin / "MERGE_HEAD").is_file()

    def snapshot():
        return (git(tree, "rev-parse", "HEAD"), (admin / "MERGE_HEAD").read_bytes(),
                git(tree, "ls-files", "--stage", "-z"),
                {p.name: (p.stat().st_mode, p.read_bytes()) for p in tree.iterdir()})

    def kept():
        before = snapshot()
        call("remove", "bot", ok=False)
        assert snapshot() == before

    assert call("inspect", "bot")["operation_in_progress"]
    assert git(tree, "ls-files", "-u", "--", "missing")
    assert b"<<" not in (tree / "missing").read_bytes()
    assert b"\xff" in (tree / "odd").read_bytes()
    kept()
    for name in ["CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"]:
        marker = admin / name
        if name.startswith("rebase"):
            marker.mkdir()
        else:
            marker.write_bytes(git(tree, "rev-parse", "HEAD"))
        kept()
        assert marker.exists()
        marker.rmdir() if marker.is_dir() else marker.unlink()

    # Keep an unresolved sibling until the final check. The runner should
    # neither decide which side to take nor rewrite markers or line endings.
    (tree / "one").write_bytes(b"resolved by hand\n")
    kept()
    git(tree, "add", "one")
    assert git(tree, "show", ":one") == b"resolved by hand\n"
    kept()
    for name, number in [("two", 2), ("three", 3)]:
        content = git(tree, "show", f":{number}:{name}")
        (tree / name).write_bytes(content)
        git(tree, "add", name)
        assert git(tree, "show", f":{name}") == content
        kept()
    line = tree / "lines"
    assert b"<<<<<<<" in line.read_bytes()
    line.write_bytes(line.read_bytes().replace(b"\n", b"\r\n"))
    kept()
    odd = tree / "odd"
    odd.write_bytes(odd.read_bytes().decode(errors="replace").encode())
    assert "\ufffd" in odd.read_text()
    kept()
    (tree / "x[1].txt").write_bytes(b"bracket\n")
    git(tree, "--literal-pathspecs", "add", "--", "x[1].txt")
    assert git(tree, "show", ":x[1].txt") == b"bracket\n"
    assert git(tree, "ls-files", "-u", "--", "x1.txt")
    kept()
    assert (tree / "copy").read_bytes() == (tree / "other").read_bytes()
    git(tree, "rm", "-q", "other")
    kept()
    (tree / "extra").write_bytes(b"manual addition\n")
    git(tree, "add", "extra")
    kept()
    (tree / "clean").chmod(0o755)
    git(tree, "update-index", "--chmod=+x", "clean")
    assert git(tree, "ls-files", "-s", "--", "clean").startswith(b"100755")
    kept()
    (tree / "clean").write_bytes(b"unstaged after merge\n")
    kept()
    for name in ["lines", "odd", "x1.txt"]:
        (tree / name).write_bytes(b"final\n")
    git(tree, "add", "-A")
    assert not git(tree, "ls-files", "-u")
    assert call("inspect", "bot")["operation_in_progress"]
    call("backup", "bot", ok=False)
    kept()
    print("merge state, conflict stages, modes and user edits retained")
