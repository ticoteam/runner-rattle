"""Replay public declaration text as inert data. Never open installer paths."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

assert __debug__
binary = Path(sys.argv[1]).resolve()
folder = Path(sys.argv[2]) / "runner-rs" / "harnesses"
sources = {s + ".toml": (folder / (s + ".toml")).read_text()
           for s in ("antigravity", "pi", "codex", "claude-code")}
claude = sources["claude-code.toml"]
codex = sources["codex.toml"]
agy = sources["antigravity.toml"]
events = []
expected = []


def add(manifests, error="", **probes):
    events.append(dict(op="release", manifests=manifests, probes=probes))
    expected.append(error)


add(sources, codex=dict(version="0.139.0"), claude=dict(version="2.1.74"))
# A provider can be shared by different runtimes.
variant = codex.replace('["openai"]', '["anthropic"]').replace(
    "broken = []", 'broken = [">=0.150.0 <0.152.0"]')
add({**sources, "codex.toml": variant}, codex=dict(version="0.140.0", latest="0.151.0"))
add({"codex.toml": codex.replace('host = "codex"', 'host = "acme"')}, "host")
add({"codex.toml": codex.replace('["openai"]', '["openai","openai"]')}, "providers")
add({"other.toml": codex}, "identity")
add({**sources, "other.toml": codex.replace('id = "codex"', 'id = "other"')}, "already_claimed")
add({**sources, "codex.toml": codex.replace('runtime = "codex"', 'runtime = "pi"')}, "already_claimed")
add({**sources, "codex.toml": codex.replace('executable = "codex"', 'executable = "agy"')}, "already_claimed")
add({**sources, "codex.toml": "catch_all = true\n" + codex}, "already_claimed")
add({"claude-code.toml": claude + '\n[variants.other]\nhost = "claude"\n'}, "syntax")
add({"claude-code.toml": claude.replace("compaction = true", "compactoin = true")}, "capabilities")
add({"claude-code.toml": claude.replace("timeout_s = 30", "timeout_s = 0")}, "capabilities")
add({"claude-code.toml": claude.replace('["http", "sse"]', '["other"]')}, "capabilities")
add({"claude-code.toml": claude.replace("seed = [", 'seed = ["../fixture", ')}, "login")
add({"codex.toml": codex.replace('["device-code",', '["other",')}, "login")
add({"codex.toml": codex.replace('method = "npm"', 'method = "apt"')}, "install.method")
add({"codex.toml": codex.replace("0.140.0", "0.140")}, "version")
add({"codex.toml": codex.replace('policy = "latest"', 'policy = "pinned"')}, "update")
add({"antigravity.toml": agy.replace("read_only = true", 'read_only = "yes"')}, "install.read_only")
add({"antigravity.toml": agy + "\n" + ("#" * 65536)}, "syntax")
add({"antigravity.toml": agy.replace("[env]", "[env]\n[env]")}, "syntax")
# Only alter the declared fake names. Nothing in these strings becomes a path.
file_row = next(line for line in codex.splitlines() if line.startswith("files = "))
original = json.loads(file_row.split("=", 1)[1])
for path in ("/fixture", "../fixture", "sub/../../fixture", "sub//fixture", "sub/", ""):
    files = json.dumps(original + [path])
    add({"codex.toml": codex.replace(file_row, "files = " + files)}, "login")
for seed in ("/fixture", "../fixture", "undeclared"):
    add({"codex.toml": codex.replace(file_row, file_row + "\nseed = " + json.dumps([seed]))}, "login")
add({"codex.toml": codex.replace(file_row, "files = []")}, "login")
extra = "files = " + json.dumps(original + ["sub/fixture"]) + '\nseed = ["sub/fixture"]\nkeychain = ["fake"]'
add({**sources, "codex.toml": codex.replace(file_row, extra)})
with tempfile.TemporaryDirectory(prefix="runner-rattle-catalog-", dir="/tmp") as root:
    result = subprocess.run([binary, "--services"], cwd=root, env=dict(HOME=root, TICO_SYNTHETIC="1"),
                            input=json.dumps(dict(config={}, assignments=[], events=events)) + "\n",
                            capture_output=True, text=True, check=True, timeout=15)
    assert all(term not in result.stdout for term in ("https://", "connect_file", '"command":', "OAUTH_TOKEN"))
    states = json.loads(result.stdout)["states"]
    assert len(states) == len(events)
    for i, case in enumerate(states):
        row, = case["actions"]
        if expected[i]:
            assert row == {"error": expected[i]}, (i, row.get("error"))
            continue
        assert "harnesses" in row, (i, row.get("error"))
        all_rows = row["harnesses"]
        assert set(all_rows) == {"antigravity", "claude-code", "codex", "pi"}
        a, c, x, p = (all_rows[k] for k in ("antigravity", "claude-code", "codex", "pi"))
        assert all(h["capabilities"]["steer"] and h["capabilities"]["persistent_session"]
                   and h["capabilities"]["resume_after_interrupt"] for h in all_rows.values())
        assert [k for k, h in all_rows.items() if h["read_only"]] == ["antigravity"]
        assert [k for k, h in all_rows.items() if h["catch_all"]] == ["pi"]
        assert a["runtime"] == "antigravity" and a["method"] == "script" and a["auto_update_disabled"]
        assert a["capabilities"]["readiness"] and not a["capabilities"].get("subscription_profiles")
        assert not a["capabilities"].get("mcp_transports")
        assert c["method"] == "npm" and c["host"] == c["runtime"] == "claude" and c["terminal"]
        caps = c["capabilities"]
        assert caps["api_keys"] == "computer" and caps["compaction"] and caps["repo_commands"]
        assert caps["sign_in"] == "json" and caps["timeout_s"] == 30
        assert x["capabilities"]["goal_runs_across_turns"] and p["capabilities"]["compaction"]
        if i == 0:
            assert "0.140.0" in x["compatibility"]["detail"] and c["compatibility"]["detail"] == ""
        elif i == 1:
            assert x["providers"] == c["providers"] and x["compatibility"]["held"]
        else:
            assert x["login_counts"] == dict(files=2, seed=1, keychain=1)
            assert c["login_counts"]["keychain"] == 1
print("Pinned harness declarations, runtime ownership and version decisions passed")
