"""Walk limits, mount tables and package files in a generated disk fixture.

Every file, package, manifest and sign-in name is created here. Mount tables
are text in the request. Nothing is mounted and no host table is read.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


GB = 1024**3
NOW = int(time.time())
OLD = NOW - 3 * 86_400
BINARY = str(Path(sys.argv[1]).resolve())
SUPERVISOR = Path(__file__).resolve().parents[2] / "supervisor.py"
CLOSED = dict(owner="bot:a", task_id="ticket", task_status="done", path="tasks/x/checkout")
BASE = dict(total_bytes=100 * GB, free_bytes=GB, now=NOW, held=[], mounts=[], keep=[],
            assigned=[], worktrees=[CLOSED], shared=[])


def request(op, live, fields):
    req = dict(BASE, op=op, **fields)
    req["recheck"] = dict(req) if live is None else live
    return req


def finish(root, proc):
    assert proc.returncode == 0, "disk command failed"
    assert str(root) not in proc.stdout
    return json.loads(proc.stdout)


def check(root, op, live=None, **fields):
    return finish(root, subprocess.run(
        [BINARY, "--disk"], cwd=root, capture_output=True, text=True, timeout=12,
        input=json.dumps(request(op, live, fields)) + "\n"))


def supervised(root, op, live=None, **fields):
    (root / "disk-fixture/request.json").write_text(json.dumps(request(op, live, fields)))
    return finish(root, subprocess.run(
        [sys.executable, str(SUPERVISOR), "--root", str(root), "--binary", BINARY, "--disk-git"],
        capture_output=True, text=True, timeout=50))


def causes(report):
    found = {}
    for row in report.get("blocked", []):
        found[row["cause"]] = found.get(row["cause"], 0) + row["count"]
    return found


def make(root, rel, content="abc"):
    path = root / "disk-fixture" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    for entry in [path, *path.parents]:
        if entry == root / "disk-fixture":
            break
        os.utime(entry, (OLD, OLD))
    return path


def prep(root):
    (root / "disk-fixture").mkdir()
    (root / "disk-fixture/.synthetic").write_text("disposable-disk-fixture-v1")


def bounds(root):
    prep(root)
    data = make(root, "tmp/closed/inner/data")
    make(root, "tmp/closed/readable")
    data.parent.chmod(0)
    try:
        # A user who can read every folder cannot exercise this refusal.
        assert not os.access(data.parent, os.R_OK), "run this fixture as an ordinary user"
        report = check(root, "apply")
        assert report["freed_bytes"] == 0 and causes(report) == {"unreadable": 1}
    finally:
        data.parent.chmod(0o700)
    assert data.read_text() == "abc" and (root / "disk-fixture/tmp/closed/readable").exists()
    assert check(root, "apply")["freed_bytes"] == 6

    files = [make(root, f"tmp/many/f{i}") for i in range(10)]
    # Ten files and their folder are eleven entries.
    for cap in (11, 100, 10**12):
        assert check(root, "plan", entry_cap=cap)["candidate_count"] == 1
    for cap in (10, 5, 0, None, "many"):
        report = check(root, "apply", entry_cap=cap)
        assert report["freed_bytes"] == 0 and causes(report) == {"too_many_entries": 1}
    # It fits when planned and has outgrown the bound before removal.
    report = check(root, "apply", live=dict(BASE, entry_cap=10), entry_cap=11)
    assert report["candidate_count"] == 1 and causes(report) == {"too_many_entries": 1}
    assert all(path.exists() for path in files)
    assert check(root, "apply", entry_cap=11)["freed_bytes"] == 30
    assert not files[0].parent.exists()
    print("walk entry bound and unread folders kept whole trees")


def mounts(root):
    prep(root)
    fixture = (root / "disk-fixture").resolve()

    def line(at):
        return f"36 29 8:1 /src {at} rw,relatime shared:1 - ext4 /dev/example rw\n"

    tree = make(root, "tmp/build/target/data")
    # The root, the fixture's parent and a sibling sharing the name's prefix.
    clear = line("/") + line(root.resolve()) + line(f"{fixture}/tmp/build0/target")
    assert check(root, "plan", mount_table="")["candidate_count"] == 1
    assert check(root, "plan", mount_table=clear)["candidate_count"] == 1
    for at in ("tmp", "tmp/build", "tmp/build/target", "tmp/build/target/data"):
        report = check(root, "apply", mount_table=clear + line(f"{fixture}/{at}"))
        assert report["freed_bytes"] == 0 and causes(report) == {"mounted": 1}
    # An unavailable table or an undecodable line says nothing about safety.
    for table in (None, [], "short line\n", clear + line("relative"), clear + line("/bad\\04"),
                  clear + line("/bad\\999")):
        report = check(root, "apply", mount_table=table)
        assert report["freed_bytes"] == 0 and causes(report) == {"unknown_usage": 1}
    # Mounted, or no longer known, between the plan and the removal.
    for live, cause in [(dict(BASE, mount_table=line(f"{fixture}/tmp/build/target")), "mounted"),
                        (dict(BASE, mount_table=None), "unknown_usage"), (dict(BASE), "unknown_usage")]:
        report = check(root, "apply", live=live, mount_table=clear)
        assert report["candidate_count"] == 1 and causes(report) == {cause: 1}
    assert tree.read_text() == "abc"
    assert check(root, "apply", mount_table=clear)["freed_bytes"] == 3
    assert not tree.exists()
    # The table escapes these characters in a path.
    for raw, escaped in [(" ", "\\040"), ("\t", "\\011"), ("\\", "\\134")]:
        tree = make(root, f"tmp/build{raw}2/target/data")
        report = check(root, "apply", mount_table=line(f"{fixture}/tmp/build{escaped}2/target"))
        assert report["freed_bytes"] == 0 and causes(report) == {"mounted": 1}
        assert tree.read_text() == "abc"
        assert check(root, "apply", mount_table=clear)["freed_bytes"] == 3
        assert not tree.exists()
    print("same-volume mount points, escaped paths and unknown tables kept whole trees")


APP = "workspace/tasks/x/checkout"
MODULES = f"{APP}/node_modules"
VENV = f"{APP}/venv"
SITE = f"{VENV}/lib/python3.12/site-packages"
UV = "home/.cache/uv"
ARCHIVE = f"{UV}/archive-v0/generated"
SRC = "home/.cargo/registry/src"
CRATE = f"{SRC}/index.example-1/cssparser-0.38.0"
TREES = [MODULES, VENV, UV, SRC]


def installed(root, site, package, members):
    rows = []
    for name, content in members.items():
        make(root, f"{site}/{name}", content)
        digest = base64.urlsafe_b64encode(hashlib.sha256(content.encode()).digest()).decode().rstrip("=")
        rows.append(f"{name},sha256={digest},{len(content)}\n")
    make(root, f"{site}/{package}.dist-info/RECORD", "".join(rows) + f"{package}.dist-info/RECORD,,\n")


def fill(root):
    """Recreate four generated caches whose packages use token and key names."""
    for tree in TREES:
        shutil.rmtree(root / "disk-fixture" / tree, ignore_errors=True)
    for name, member in [("postcss", "lib/tokenize.js"), ("js-tokens", "index.js"),
                         ("@example/parser", "lib/tokens/tokenizer.d.ts")]:
        make(root, f"{MODULES}/{name}/package.json", json.dumps(dict(name=name)))
        make(root, f"{MODULES}/{name}/{member}")
    make(root, f"{VENV}/pyvenv.cfg", "home = generated\n")
    installed(root, SITE, "packaging-1.0", {"packaging/_tokenizer.py": "pass\n"})
    installed(root, ARCHIVE, "certifi-1.0", {"certifi/cacert.pem": "generated certificate label\n"})
    installed(root, ARCHIVE, "tokenizers-1.0", {"tokenizers/__init__.py": "pass\n",
                                              "tokenizers-1.0.dist-info/METADATA": "Name: tokenizers\n"})
    make(root, f"{CRATE}/Cargo.toml", '[package]\nname = "cssparser"\nversion = "0.38.0"\n\n'
         '[dependencies.other]\nversion = "9.0.0"\n')
    make(root, f"{CRATE}/src/tokenizer.rs")


def packages(root):
    prep(root)
    outside = [
        make(root, "home/.ssh/config"), make(root, "home/.cargo/bin/tool"),
        make(root, f"{APP}/.left-behind/slot/files/node_modules/postcss/package.json", '{"name":"postcss"}'),
        make(root, f"{APP}/.left-behind/slot/files/node_modules/postcss/tokenize.js"),
        make(root, f"{APP}/source.js"),
    ]

    def refused(tree, cause="credential_name", run=supervised):
        """Try to remove just this tree. The other three are on the keep list."""
        report = run(root, "apply", keep=[other for other in TREES if other != tree])
        assert report["freed_bytes"] == 0, tree
        assert causes(report) == {"protected": 3, cause: 1}, (tree, causes(report))
        assert all(path.exists() for path in outside)

    fill(root)
    # Without the supervisor there is no digest for a wheel's own file.
    plain = check(root, "plan")
    assert plain["candidate_count"] == 2 and causes(plain) == {"credential_name": 2}
    assert supervised(root, "plan")["candidate_count"] == 4

    crate = "index.example-1/cssparser-0.38.0"
    for tree, rel, run in [
        # Sign-in names and retained work, inside a package with a manifest.
        (MODULES, "postcss/Cookies", check), (MODULES, "postcss/auth.json", check),
        (MODULES, "postcss/id_token.js", check), (MODULES, "postcss/.left-behind/slot/index.js", check),
        (SRC, f"{crate}/id_ed25519", check), (SRC, f"{crate}/src/credentials.rs", check),
        (VENV, "lib/python3.12/site-packages/packaging/auth.json", supervised),
        (UV, "archive-v0/generated/certifi/credentials.json", supervised),
        # Keys and data that no checksum covers.
        (MODULES, "postcss/lib/server.pem", check), (MODULES, "postcss/token.json", check),
        (SRC, f"{crate}/tests/server.key", check),
        (UV, "archive-v0/generated/certifi/other.pem", supervised),
        # Outside any package, in a hidden folder, or in one with no manifest.
        (MODULES, "server.pem", check), (MODULES, "token.js", check),
        (MODULES, "postcss/.cache/token.js", check), (MODULES, "unowned/token.js", check),
        (MODULES, "tokens/item", check), (SRC, "index.example-1/token.rs", check),
        (SRC, "index.example-1/other-1.0.0/src/token.rs", check),
        (UV, "archive-v0/generated/tokens/item", supervised),
        (UV, "archive-v0/generated/tokenizers/notes", supervised),
        (MODULES, "js-tokens/notes", check),
        (MODULES, "@example/parser/lib/tokens/notes", check),
    ]:
        fill(root)
        extra = make(root, f"{tree}/{rel}")
        refused(tree, run=run)
        assert extra.read_text() == "abc", rel

    # Package metadata has to describe the package, and its current content.
    for tree, rel, content, run in [
        (MODULES, "postcss/package.json", '{"name":"different"}', check),
        (MODULES, "postcss/package.json", "{", check),
        (SRC, f"{crate}/Cargo.toml", '[package]\nname = "cssparser"\nversion = "0.38.1"\n', check),
        (SRC, f"{crate}/Cargo.toml", '[other]\nname = "cssparser"\nversion = "0.38.0"\n', check),
        (UV, "archive-v0/generated/certifi/cacert.pem", "changed", supervised),
        (VENV, "lib/python3.12/site-packages/packaging/_tokenizer.py", "changed", supervised),
    ]:
        fill(root)
        changed = make(root, f"{tree}/{rel}", content)
        refused(tree, run=run)
        assert changed.read_text() == content, rel

    # A link to a sign-in folder keeps its cache and is never followed.
    for tree, folder in [(MODULES, "postcss/lib"), (UV, "archive-v0/generated/certifi")]:
        for target in (outside[0].parent, Path("../" * 12) / "missing"):
            fill(root)
            link = root / "disk-fixture" / tree / folder / "link"
            link.symlink_to(target, target_is_directory=True)
            refused(tree, "live_file")
            assert link.is_symlink()

    fill(root)
    size = sum(path.stat().st_size for tree in TREES
               for path in (root / "disk-fixture" / tree).rglob("*") if path.is_file())
    report = supervised(root, "apply")
    assert report["freed_bytes"] == size and causes(report) == {}
    assert not any((root / "disk-fixture" / tree).exists() for tree in TREES)
    assert all(path.exists() for path in outside)
    print("package token sources and checked keys went, sign-ins, unowned names and links stayed")


for case in [bounds, mounts, packages]:
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as directory:
        case(Path(directory))
