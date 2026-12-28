"""Synthetic usage endpoint and hub. No credentials, redirects or external addresses."""
import json
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_http import Fixture, ReplyHandler

HOST = str(Path(__file__).resolve().parents[2] / "supervisor.py")
LOGINS = "/api/v2/runner-claude-logins"
READ = "/api/oauth/usage?cedar_ember=1&skip_spend=1"
VERSION = "2.1.332"
SUCCESS = dict(seven_day=dict(utilization=42, resets_at="2030-01-01T00:00:00Z"),
               cedar_ember=dict(eligible=True, next_grant_id="fixture-grant", grants=[
                   dict(id="fixture-grant", resets_left=2, usable_now=True, type="weekly")]))


class Hub(ReplyHandler):
    def do_GET(self):
        h = self.server
        if self.path.startswith("/api/oauth/"):
            h.reads.append((self.path, self.headers))
            data = json.dumps(h.data).encode()
            self.send_response(h.code)
            for key, value in h.headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            if self.path == "/redirected":
                h.redirects += 1
            self.reply([])

    def do_POST(self):
        h = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == LOGINS and not h.offered:
            h.offered = True
            self.reply(dict(usage=[dict(id="read", subscription="plan", synthetic=True)]))
        elif self.path == LOGINS + "/plan/usage":
            h.reports.append(data)
            self.reply({})
            h.finished.set()
        elif self.path.endswith("/runners/heartbeat"):
            self.reply(dict(turns_at_once=1, subscription_accounts=True))
        else:
            self.reply({})


def case(binary, code, data, headers, expected, version=VERSION):
    with Fixture(("127.0.0.1", 0), Hub) as h, tempfile.TemporaryDirectory(
            prefix="runner-rattle-", dir="/tmp") as folder:
        h.finished = threading.Event()
        h.reports, h.reads, h.offered, h.redirects = [], [], False, 0
        h.code, h.headers, h.data = code, headers, data
        config = dict(runner_id="usage", token="synthetic", projects_dir="projects",
                      url=f"http://127.0.0.1:{h.server_port}", synthetic_accounts=True,
                      synthetic_usage_port=h.server_port)
        if version is not None:
            config["synthetic_usage_version"] = version
        (Path(folder) / "runner.json").write_text(json.dumps(config))
        args = [sys.executable, HOST, "--root", folder, "--binary", binary, "run"]
        with h.run(args, (code, version)):
            assert h.finished.wait(20), (code, h.offered, len(h.reads))
        assert h.redirects == 0 and len(h.reports) == 1
        if version == "invalid":
            assert not h.reads
        else:
            [(path, sent)] = h.reads
            agent = "claude-cli" + ("/" + version if version else "")
            assert path == READ and sent["User-Agent"] == agent + " (external, cli)"
            assert sent["Accept"] == "application/json" and sent["anthropic-beta"] == "oauth-2025-04-20"
            assert sent["Authorization"] == "Bearer synthetic-fixture"
        report = h.reports[0]
        if expected == "ok":
            assert report["id"] == "read" and report["state"] == "succeeded", report
            assert report["seven_day"]["used_percent"] == 42
            assert report["reset_credits"]["available"] == 2
            assert "fixture-grant" not in json.dumps(report)
        else:
            assert report == dict(id="read", **expected), report
        print("usage report", code, version, report["state"])


binary = str(Path(sys.argv[1]).resolve())
failed = dict(state="failed")
case(binary, 200, SUCCESS, {}, "ok")
case(binary, 200, SUCCESS, {}, "ok", None)
case(binary, 200, SUCCESS, {}, failed, "invalid")
case(binary, 200, {}, {}, failed)
for value, seconds in [("17", 17), ("invalid", None), ("18446744073709551616", None)]:
    case(binary, 429, {"message": "Retry-After: 90"}, {"rEtRy-AfTeR": value},
         dict(state="limited", retry_after=seconds))
case(binary, 302, SUCCESS, {"Location": "/redirected"}, failed)
case(binary, 503, SUCCESS, {}, failed)
