"""Prepare an application fingerprint for both Bazel and the syntax diagnostic."""
from hashlib import sha256
from pathlib import Path

def build_id():
    names = ["BUILD.bazel", "MODULE.bazel", ".bazelversion", "ci/stamp.py",
             "supervisor.py", "child_reaper.c", "ci/reaper.sh", "sqlite_bridge.py"]
    files = [Path(name) for name in names]
    for folder in ("src", "proofs", "specs", "lemmas", "harnesses"):
        files.extend(p for p in Path(folder).rglob("*") if p.is_file())
    digest = sha256()
    for path in sorted(files, key=lambda f: f.as_posix()):
        data = path.read_bytes()
        digest.update(path.as_posix().encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    return digest.hexdigest()[:16]


if __name__ == "__main__":
    stamp = build_id()
    out = Path("source_id.bzl")
    contents = f'RUNNER_BUILD_ID = "{stamp}"\n'
    if not out.exists() or out.read_text() != contents:
        out.write_text(contents)
    print(stamp)
