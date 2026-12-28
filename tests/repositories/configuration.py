"""Constrain competing Git config writers to a single generated checkout."""
from pathlib import Path
import subprocess
import tempfile
from gitrun import observed


def exercise(binary, create, git, fixture):
    for case in ("install", "edit", "pending", "replacement", "readonly"):
        with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
            root = Path(tmp)
            work = root / "repository-fixture"
            create(work / "sources/local")
            base = work / "bases/demo__local"
            folder = base / ".git"
            config = folder / "config"
            lock = folder / "config.lock"
            backup = folder / "tico-config-backup-fixture"
            spec = dict(full_name="demo/local", source="local", configure_mirror=True)
            req = dict(op="sync", now=1, force=True, repositories=[spec])
            assert fixture(root, **req)["rows"][0]["state"] == "ready"
            original = config.read_bytes()
            origin = git(base, "remote", "get-url", "origin")
            assert not backup.exists() and not lock.exists()
            changed = []

            def interfere(op, env):
                if op["op"] != "sha256" or changed:
                    return
                during = case in ("install", "replacement")
                if lock.exists() != during:
                    return
                assert config.read_bytes() == original
                if case == "readonly":
                    folder.chmod(0o555)
                elif case in ("install", "edit"):
                    result = subprocess.run(["/usr/bin/git", "config", "--local", "user.name", "Other writer"],
                                            cwd=base, env=env, capture_output=True, timeout=5)
                    assert (result.returncode != 0) == during
                    if during:
                        assert lock.exists() and config.read_bytes() == original
                else:
                    if during:
                        lock.rename(folder / "moved")
                    lock.write_bytes(b"pending writer")
                changed.append(config.read_bytes())

            original_mode = folder.stat().st_mode & 0o777
            try:
                result = observed(root, binary, req, interfere)
            finally:
                if case == "readonly":
                    folder.chmod(original_mode)
            assert len(changed) == 1
            if case == "install":
                assert result["state"] == "ready" and not lock.exists()
                assert backup.read_bytes() == original and config.read_bytes().startswith(original)
                assert all(p.stat().st_mode & 0o777 == 0o600 for p in (config, backup))
                assert git(base, "remote", "get-url", "origin") == origin
                assert git(base, "remote", "get-url", "tico-mirror") == "../../mirrors/demo__local"
                installed = config.read_bytes()
                assert fixture(root, **req)["rows"][0]["state"] == "ready"
                assert config.read_bytes() == installed
                git(base, "config", "--local", "user.name", "After repair")
                assert git(base, "config", "user.name") == "After repair"
            else:
                assert result["state"] == "failed" and not backup.exists()
                assert config.read_bytes() == changed[0]
                if case == "readonly":
                    assert "read-only repository" in result["error"] and not lock.exists()
                    assert config.read_bytes() == original and not list(folder.glob("*repair*"))
                elif case == "edit":
                    assert not lock.exists() and git(base, "config", "user.name") == "Other writer"
                else:
                    assert lock.read_bytes() == b"pending writer"
    print("atomic generated config and competing Git writers passed", flush=True)
