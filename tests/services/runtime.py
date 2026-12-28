"""Typed runtime probes and gated model listings from fake children."""
from pathlib import Path
import json
import sys
import tempfile
import time

assert __debug__
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"


class Hub(ReplyHandler):
    def do_GET(self):
        if self.path.endswith("/config"):
            self.server.asked = True
            self.reply(dict(readiness_listed_models=True, readiness_listed_legacy=self.server.legacy))
        elif self.path.endswith("/runners/assignments"):
            self.reply([dict(bot="relationship-worker", state="active", runner_id="sim",
                             config=dict(runtime="antigravity"))])
        else:
            self.reply({})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/runners/heartbeat"):
            if self.reply(dict(subscription_accounts=True)):
                self.server.reports.append(body["readiness"])
            return
        self.reply({})


def exercise(root, server, legacy):
    server.legacy, server.asked, server.reports = legacy, False, []
    receipt = root / "calls.txt"
    receipt.write_text("")
    config = dict(runner_id="sim", url=f"http://127.0.0.1:{server.server_port}", synthetic_accounts=True,
                  fixture_epoch_s=1760000000,
                  runtimes={name: dict(probe="demo") for name in ["antigravity", "claude", "codex"]})
    (root / "runner.json").write_text(json.dumps(config))
    args = [sys.executable, supervisor, "--root", root, "--binary", binary, "run"]
    with server.run(args, "runtime") as child:
        until = time.monotonic() + 15
        while child.poll() is None and time.monotonic() < until:
            if server.reports:
                rows = server.reports[-1]["runtimes"]
                if (rows["codex"]["authenticated"] == "missing" and rows["claude"]["authenticated"] == "ready"
                        and rows["antigravity"].get("listed_models")
                        and "initialize claude" in receipt.read_text()
                        and (not legacy or rows["claude"].get("listed_models"))):
                    break
            time.sleep(.03)
        else:
            raise AssertionError("runtime probes did not produce a heartbeat")
        assert server.asked
        assert "account" not in rows["codex"]
        assert rows["antigravity"]["version"] == "1.5.16"
        assert rows["claude"]["account"]["email"] == "demo@example.test"
        assert "claude-fable-5-1" in rows["claude"]["models"]
        assert "claude-fable-5-2" not in rows["claude"]["models"]
        assert "claude-opus-5-6" not in rows["claude"]["models"]
        assert rows["claude"]["account"]["checked_at"].startswith("2025-10-09T08:53:")
        assert server.reports[-1]["bots"]["relationship-worker"]["ready"]
        assert rows["antigravity"]["listed_models"] == [
            dict(slug="gemini-demo", efforts=["low", "high"], default_effort="high", display_name="Demo")]
        if legacy:
            assert rows["claude"]["listed_models"] == [
                dict(slug="demo", efforts=["high"], default_effort=None, display_name="Demo"),
                dict(slug="older", efforts=[], default_effort=None, display_name=None, legacy=True)]
        else:
            assert all("listed_models" not in r["runtimes"]["claude"] for r in server.reports)
        assert sorted(receipt.read_text().splitlines()) == [
            "initialize claude", "probe antigravity", "probe claude", "probe codex"]
        assert "private-marker" not in json.dumps(server.reports)


with tempfile.TemporaryDirectory(prefix="runner-rattle-runtime-", dir="/tmp") as directory:
    root = Path(directory)
    (root / "fake").mkdir()
    (root / "fake/tool.py").write_text("""
import sys,json,os
op,kind,label=sys.argv[1:]
assert label == "demo"
assert "TMPDIR" not in os.environ
if kind != "antigravity":
    assert "AGY_CLI_DISABLE_AUTO_UPDATE" not in os.environ
with open("calls.txt", "a") as calls:
    calls.write(op + " " + kind + "\\n")
reply = dict(synthetic=True, private="private-marker", version="1.2.3", installed=True, authenticated="ready")
if kind == "codex":
    reply["account_read"] = dict(result=dict(account=None,requiresOpenaiAuth=True))
elif kind == "antigravity":
    reply["version"] = "1.5.16" if os.environ.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true" else "updating"
    reply["models_output"] = "Demo models\\ngemini-demo-high Demo (High)\\ngemini-demo-low Demo (Low)"
elif op == "initialize":
    reply["response"] = dict(request_id="tico-models",subtype="success",response=dict(models=[
        dict(resolvedModel="demo",displayName="Demo",supportedEffortLevels=["high"]),
        dict(resolvedModel="older",overflow=True)]))
elif kind == "claude":
    reply.update(loggedIn=True, email="demo@example.test", subscriptionType="Pro",
                 version="2.1.320 (Claude Code)")
print(json.dumps(reply))
""")
    with Fixture(("127.0.0.1", 0), Hub) as server:
        exercise(root, server, True)
        exercise(root, server, False)
print("Synthetic runtime probes and legacy model-list negotiation passed")
