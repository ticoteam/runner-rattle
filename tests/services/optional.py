"""Opt-in synthetic display and browser session schedules."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
page = dict(url="http://127.0.0.1:8756/page", elements=[dict(role="link", href="unused")])
config = dict(synthetic_screen=True, screen=True, fake_vnc=True, runner_id="sim",
              projects_dir="bots", synthetic_integrations=dict(
                  displays=[dict(bot="demo", display=":121"), dict(bot="bad", display=":7")],
                  pages=[page], browser_version="123"))
features = dict(features=dict(screen_v1=True, screen_displays_v1=True))
session = dict(session_id="demo", control=True, authorized=True, display=":121")
sessions = dict(sessions=[session, dict(session), dict(session, session_id="../skip"),
                          dict(session_id="view", control=True)])


def replay(root, settings, events):
    query = dict(config=settings, events=events)
    run = subprocess.run([binary, "--services"], input=json.dumps(query) + "\n", cwd=root,
                         env={"TICO_SYNTHETIC": "1", "HOME": str(root)}, text=True,
                         capture_output=True, check=True, timeout=15)
    return [row["actions"] for row in json.loads(run.stdout)["states"]]


def answer(tag, body, status=200):
    return dict(id="svc-optional", op="answer", tag=tag, status=status, body=body)


def tick(ms):
    return dict(op="tick", at_ms=ms)


def timing(root):
    rows = replay(root, config, [
        tick(0), answer("features", features), dict(op="screen_wake", pushed=True), tick(1),
        answer("sessions", sessions), tick(2), dict(op="readiness"), tick(19999), tick(20001),
        answer("sessions", sessions), tick(20002), dict(op="screen_wake", pushed=False), tick(20003),
        answer("sessions", {}), tick(30002), tick(30003), dict(op="shutdown"),
    ])
    assert rows[0][0]["path"] == "runners/desired"
    assert rows[3][0]["path"] == "runners/me/screen/sessions"
    assert [row["args"] for row in rows[5]] == [["demo", "control", ":121"], ["view", "view", ":99"]]
    assert rows[6][0]["screen"]["displays"] == [{"bot": "demo", "display": ":121"}]
    assert not rows[7] and rows[8] == rows[3] and not rows[10]
    assert rows[12] == rows[3] and not rows[14] and rows[15] == rows[3]
    assert [row["signal"] for row in rows[16]] == ["KILL", "KILL"]
    absent = replay(root, dict(config, fake_vnc=False),
                    [tick(0), answer("features", features), tick(2), dict(op="readiness")])
    assert not absent[2] and absent[-1][0]["screen"] == dict(available=False, reason="VNC is not running")
    off = replay(root, config, [tick(0), answer("features", {}, 404), tick(2), dict(op="readiness")])
    assert not off[2] and "screen" not in off[-1][0]
    rows = replay(root, dict(config, synthetic_screen=False, synthetic_browser=True), [
        tick(0), answer("commands", {}, 503), tick(999), tick(1000),
        answer("commands", {}, 404), tick(300999), tick(301000),
        answer("commands", {"commands": []}), tick(305999), tick(306000),
    ])
    assert rows[0][0]["path"] == "runner-browser-commands?wait=25"
    assert not rows[2] and not rows[5] and not rows[8] and rows[0] == rows[3] == rows[6] == rows[9]
    def display(aid):
        attempt = dict(id=aid, bot="bot:demo", integrations=dict(screen=True))
        return dict(op="display", attempt=attempt)
    rows = replay(root, config, [
        tick(0), answer("features", features), display("a"), display("b"), display("a"),
        dict(op="readiness"), dict(op="display_end", id="a"), display("c"),
        dict(op="display_end", id="b"), dict(op="display_end", id="c"), dict(op="readiness"),
    ])
    assert [rows[i] for i in (2, 3, 4, 7)] == [["122"], ["123"], ["122"], ["122"]]
    assert [d["display"] for d in rows[5][0]["screen"]["displays"]] == [":122", ":123", ":121"]
    assert len(rows[-1][0]["screen"]["displays"]) == 1
    disabled = dict(config, synthetic_integrations=dict(turn_displays="OFF"))
    assert replay(root, disabled, [display("a")]) == [[None]]


def browser_slots(root):
    browser = dict(config, synthetic_browser=True, synthetic_screen=False)
    def new(i):
        return dict(id=f"open{i}", profile=f"p{i}", verb="open", args=dict(url=page["url"]))
    def ack(name):
        return dict(answer("report", {}), id=f"svc-optional-browser-{name}")
    initial = [new(i) for i in range(8)]
    extra = [new(8), new(9)]
    reads = [dict(id=f"read{i}", profile=f"p{i}", verb="read") for i in range(10)]
    rows = replay(root, browser, [
        tick(0), answer("commands", dict(commands=initial)), tick(1),
        *[ack(entry["id"]) for entry in initial],
        answer("commands", dict(commands=extra)), tick(2),
        *[ack(entry["id"]) for entry in extra], dict(op="readiness"),
        answer("commands", dict(commands=reads)), tick(3), dict(op="shutdown"), dict(op="readiness"),
    ])
    assert rows[-5][0]["browser"]["open"] == 8 and rows[-1][0]["browser"]["open"] == 0
    results = [r["body"] for r in rows[-3] if r["tag"] == "report"]
    assert len(results) == 10 and [r["ok"] for r in results] == [False] * 2 + [True] * 8
    assert all(r["error"] == "session_lost" for r in results[:2])
    rows = replay(root, browser, [
        tick(0), answer("commands", dict(commands=[new(0), dict(reads[0], expires_in=.5)])), tick(1),
        answer("commands", dict(commands=[new(0), new(1)])), tick(2), tick(250), ack("open0"), tick(251),
        dict(op="close", closed=True), answer("commands", dict(commands=[new(2)])), tick(300),
        dict(op="shutdown"), dict(op="readiness"),
    ])
    assert [r["key"] for r in rows[2] if r["tag"] == "report"] == ["browser-report-open0"]
    assert [r["key"] for r in rows[4] if r["tag"] == "report"] == ["browser-report-open1"]
    assert not rows[5] and rows[7][0]["body"]["error"] == "browser_timeout"
    assert not rows[10] and rows[12][0]["browser"]["open"] == 0
    # A failed launch cannot occupy a slot. A late receipt from that
    # generation cannot close its replacement. Expiry reaps the latter.
    first, second = "svc-optional-page-1", "svc-optional-page-2"
    retry = dict(new(0), id="again")
    rows = replay(root, dict(browser, synthetic_browser_process=True), [
        tick(0), answer("commands", dict(commands=[dict(new(0), expires_in=.5)])),
        tick(1), dict(op="readiness"), tick(251), ack("open0"),
        answer("commands", dict(commands=[retry])), tick(252),
        dict(op="exit", id=first), tick(253), dict(op="in", id=second, line="ready"),
        tick(254), ack("again"), dict(op="exit", id=first),
        tick(255), dict(op="readiness"), tick(900253), dict(op="readiness"),
    ])
    assert [r["id"] for r in rows[2] if r.get("op") == "spawn"] == [first]
    assert rows[3][0]["browser"]["open"] == 0
    assert [r["id"] for r in rows[4] if r.get("signal") == "KILL"] == [first]
    assert [r["body"]["error"] for r in rows[4] if r.get("tag") == "report"] == ["browser_timeout"]
    assert not any(r.get("op") == "spawn" for r in rows[7])
    assert [r["id"] for r in rows[9] if r.get("op") == "spawn"] == [second]
    assert [r["body"]["ok"] for r in rows[11] if r.get("tag") == "report"] == [True]
    assert rows[15][0]["browser"]["open"] == 1
    assert [r["id"] for r in rows[16] if r.get("signal") == "KILL"] == [second]
    assert rows[17][0]["browser"]["open"] == 0


def display_slots(root):
    slots = [dict(display=":99", live_lock=True, fixture_owner="demo"),
             dict(display=":100", listening=True, fixture_owner="unknown"),
             dict(display=":101", live_lock=False, listening=False)]
    def screen(**settings):
        req = dict(op="screen", config=dict(config, synthetic_integrations=settings))
        reply = subprocess.run([binary, "--integrations"], cwd=root, input=json.dumps(req) + "\n",
                               text=True, capture_output=True, timeout=10, check=True,
                               env={"TICO_SYNTHETIC": "1", "HOME": str(root)})
        return json.loads(reply.stdout)
    assert screen(display_slots=slots)["display"] == ":101"
    assert screen(display_slots=slots, display_override=" :0 ")["display"] == ":0"
    for invalid in ("101", ":-1", "localhost:101", ":123456"):
        assert not screen(display_override=invalid)["available"]
    assert "demo" in screen(display_override=":99", display_slots=slots)["reason"]
    assert "unknown" not in screen(display_override=":100", display_slots=slots)["reason"]
    all_used = [dict(display=f":{n}", listening=True) for n in range(99, 121)]
    assert not screen(display_slots=all_used)["available"]
    launch = dict(fixture_owner="one", locked_by="one", display=":99", listening=True)
    assert screen(display_start=launch)["available"]
    assert not screen(display_start=dict(launch, listening=False))["available"]
    assert not screen(display_start=dict(launch, locked_by="another"))["available"]


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, code=200):
        payload = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path.endswith("/runners/assignments"):
            self.reply([dict(bot="demo", runner_id="sim", state="active", config=dict(runtime="pi"))])
        elif self.path.endswith("/runners/desired"):
            self.reply(features)
        elif self.path.endswith("/runners/me/screen/sessions"):
            self.reply(sessions)
        elif self.path.endswith("/runner-browser-commands?wait=25"):
            self.server.reads += 1
            commands = [
                dict(id="first", verb="open", profile="test", args=dict(url=page["url"])),
                dict(id="read", verb="read", profile="test"),
                dict(id="bad", verb="fill", profile="test", value="must-be-omitted"),
                dict(id="late", verb="open", profile="test", expires_in=0),
            ] if self.server.reads == 1 else (
                [dict(id="cross", verb="read", profile="other")] if self.server.reads == 2 else [])
            self.reply(dict(commands=commands))
        else:
            self.reply([])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/jobs/claim") and not self.server.claimed:
            self.server.claimed = True
            self.reply(dict(attempt=dict(id="holder", bot="demo", prompt="fixture",
                       config=dict(runtime="pi"), integrations=dict(screen=True), lease_seconds=60)))
            return
        if self.path.endswith("/attempts/holder/events"):
            self.reply(dict(ack_seq=body["events"][-1]["seq"]))
            return
        if self.path.endswith("/attempts/holder/complete"):
            self.server.result = body
        if self.path.endswith("/runners/heartbeat"):
            self.server.beats.append(body)
        if self.path.endswith("/report"):
            name = self.path.split("/")[-2]
            self.server.reports.setdefault(name, []).append((self.headers["Idempotency-Key"], body))
            if name == "read" and len(self.server.reports[name]) == 1:
                self.server.read_started.set()
                assert self.server.crossed.wait(4)
                assert "bad" not in self.server.reports and "late" not in self.server.reports
                self.reply({}, 503)
                return
            if name == "cross":
                assert self.server.read_started.wait(4)
                self.server.crossed.set()
            if name == "bad":
                assert len(self.server.reports["read"]) == 2
        self.reply({})


def exercise(root, server):
    (root / "fake").mkdir()
    repo = root / "bots" / "bot-demo"
    repo.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("fixture")
    (repo / "bot.yaml").write_text(
        "tools:\n  - service: board\n    mcp: {url: https://example.test/board, transport: http}\n")
    (root / "fake/mcp.py").write_text("""
import sys, json
assert sys.argv[1:] == ["sample", "http"]
print(json.dumps(dict(synthetic=True, status=200)))
""")
    (root / "fake/screen.py").write_text("""
import pathlib, sys
session, mode, display = sys.argv[1:]
pathlib.Path(session).write_text(mode + " " + display)
""")
    (root / "fake/pi.py").write_text("""
import os, sys, json
assert "DISPLAY" not in os.environ
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        label = os.environ["TICO_FIXTURE_DISPLAY"]
        print(json.dumps(dict(type="message_end",message=dict(role="assistant",content=label))),flush=True)
        print(json.dumps(dict(type="agent_settled")),flush=True)
""")
    server.result, server.claimed = {}, False
    server.read_started, server.crossed = threading.Event(), threading.Event()
    server.reports, server.reads, server.beats = {}, 0, []
    settings = dict(config, synthetic_browser=True, url=f"http://127.0.0.1:{server.server_port}")
    settings["synthetic_integrations"] = dict(config["synthetic_integrations"], mcp_probes=dict(board="sample"),
                                              browser_launch=dict(platform="linux"))
    (root / "runner.json").write_text(json.dumps(settings))
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 12
        reports = server.reports
        while not (server.result and len(reports.get("read", [])) == 2 and "late" in reports and
                   server.crossed.is_set() and server.reads >= 3 and
                   (root / "demo").is_file() and (root / "view").is_file() and any(
                       b["readiness"]["browser"]["open"] == 1 and "screen_v1" in b["capabilities"] and
                       b["readiness"]["bots"]["demo"]["tools"][0]["mcp"]["status"] == "reachable"
                       for b in server.beats)):
            assert time.monotonic() < end, "optional fixtures did not settle"
            time.sleep(.02)
        assert (root / "demo").read_text() == "control :121"
        assert server.result["outcome"] == "completed" and server.result["text"] == "122"
        assert (root / "view").read_text() == "view :99"
        assert "browser_v1" in server.beats[0]["capabilities"]
        assert "screen_v1" not in server.beats[0]["capabilities"]
        assert "must-be-omitted" not in json.dumps(reports)
        assert reports["first"] == [("browser-report-first", dict(ok=True, signed_in=None))]
        prefs = root / "fixture-browsers/test/profile/Default/Preferences"
        assert json.loads(prefs.read_text())["profile"] == dict(exit_type="Normal", exited_cleanly=True)
        assert (root / "fixture-browsers/test/xdg/cache").is_dir()
        assert reports["bad"][0][1]["error"] == "credentials_disabled"
        assert reports["late"][0][1]["error"] == "browser_timeout"
        assert reports["cross"][0][1]["error"] == "session_lost"
        assert list(reports).index("read") < list(reports).index("bad") < list(reports).index("late")
        first, second = reports["read"]
        assert first == second and first[0] == "browser-report-read"
        assert json.loads(first[1]["text"]) == [dict(role="link", ref="e1")]
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert child.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-optional-", dir="/tmp") as tmp:
    folder = Path(tmp)
    timing(folder)
    browser_slots(folder)
    display_slots(folder)
    with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(folder, hub)
        finally:
            hub.shutdown()
            thread.join(timeout=5)
print("Synthetic display and browser capability negotiation, polling, reporting and retry passed")
