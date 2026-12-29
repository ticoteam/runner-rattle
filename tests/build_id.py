"""Independent checkout manifest for the build-id contract in main.rs:697."""
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
FIXED = {"BUILD.bazel", "MODULE.bazel", ".bazelversion", "ci/stamp.py",
         "ci/reaper.sh", "child_reaper.c", "supervisor.py", "sqlite_bridge.py"}
TREES = {"src", "proofs", "specs", "lemmas", "harnesses"}


def manifest():
    names = subprocess.check_output(["git", "ls-files", "-z", "--", *sorted(FIXED | TREES)], cwd=ROOT)
    paths = [Path(p.decode()) for p in names.split(b"\0") if p]
    assert FIXED <= {p.as_posix() for p in paths}
    assert {"src/main.rt", "proofs/Lib.antt"} <= {p.as_posix() for p in paths}
    assert all((ROOT / p).is_file() and not (ROOT / p).is_symlink() for p in paths)
    return sorted(paths, key=lambda p: p.as_posix().encode())


def expected(root, paths):
    with tempfile.TemporaryFile() as framed:
        for path in paths:
            data = (root / path).read_bytes()
            framed.write(f"{path.as_posix()}\0{len(data)}\0".encode())
            framed.write(data)
        framed.seek(0)
        return subprocess.check_output(["/usr/bin/sha256sum"], stdin=framed)[:16].decode()


def main(binary):
    paths = manifest()
    original = expected(ROOT, paths)
    assert subprocess.check_output([binary, "--build-id"], timeout=10).strip() == original.encode()
    # Probe the stamping tool on a disposable copy. No edits to build inputs.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for path in paths:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes((ROOT / path).read_bytes())

        def stamp():
            return subprocess.check_output([sys.executable, "ci/stamp.py"], cwd=root, timeout=10).decode().strip()

        (root / "README.md").write_text("documentation only")
        assert stamp() == original
        for name in ("src/main.rt", "proofs/Lib.antt", "supervisor.py", "child_reaper.c", "sqlite_bridge.py"):
            path = root / name
            before = path.read_bytes()
            path.write_bytes(before + b"\n")
            changed = expected(root, paths)
            assert changed != original and stamp() == changed, name
            path.write_bytes(before)
        assert stamp() == original
    print("checkout build ID, documentation exclusion and five input changes passed")


if __name__ == "__main__":
    assert __debug__
    main(Path(sys.argv[1]).resolve(strict=True))
