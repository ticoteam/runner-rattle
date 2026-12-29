"""Synthetic integration checks. Network traffic is limited to the loopback fixture."""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def call(exe, entry, *requests):
    stdin = "".join(json.dumps(req) + "\n" for req in requests)
    with TemporaryDirectory() as root:
        result = subprocess.run([exe, entry], input=stdin, cwd=root, text=True, capture_output=True,
                                timeout=15, env=dict(HOME=root, TICO_SYNTHETIC="1"))
    check(result.returncode == 0, "integration process failed")
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    check(len(rows) == len(requests), "reply count")
    return rows


def integration(op, **fields):
    return call(binary, "--integrations", dict(op=op, **fields))[0]


def browser():
    local = "http://127.0.0.1:8181/"
    pages = [dict(url=local, elements=[dict(role="link", href=local + "page")]),
             dict(url=local + "page", elements=[dict(role="textbox", value="hidden-marker")])]
    commands = []

    def command(verb, at_ms=0, profile="bot_1", **args):
        commands.append(dict(verb=verb, id=str(len(commands)), at_ms=at_ms, args=args, profile=profile))

    command("read")
    command("open", url="https://example.invalid")
    command("open", profile="../profile", url=local)
    command("open", url=local)
    command("read")
    command("click", ref="e1")
    command("type", ref="e1")
    command("read")
    command("type", ref="e1", text="typed-marker")
    command("back")
    command("read", at_ms=900000)
    for i in range(9):
        command("open", at_ms=901000 + i, profile=f"case_{i}", url=local)
    output = integration("browser", pages=pages, commands=commands)
    rows = output["results"]
    check([x.get("code") for x in rows[:3]] == ["session_lost", "site_refused", "invalid_profile"],
          "profile and website boundaries")
    check(rows[4]["elements"] == [dict(ref="e1", role="link")] and rows[5]["page"] == 1, "navigation")
    check(rows[6]["code"] == "stale_ref" and rows[8]["ok"], "reference invalidation")
    check(rows[9]["page"] == 0 and rows[10]["code"] == "session_lost", "history and idle")
    check(output["open"] == 8 and "marker" not in json.dumps(output), "session cap and privacy")
    print("PASS browser fixtures")


def screen():
    check(not integration("screen", config=dict(cloud_machine=True, screen=False))["screen"], "screen opt-out")
    cfg = dict(screen_override="on", screen=False, fake_vnc=True)
    check(integration("screen", config=cfg, session=dict(control=True))["endpoint"] == "view", "view default")
    session = dict(control=True, authorized=True, display=":121")
    result = integration("screen", config=cfg, session=session)
    check(result["endpoint"] == "control" and result["width"] == 1440, "control display")
    check(not integration("screen", config=cfg, session=dict(display=":900"))["ok"], "display range")
    print("PASS synthetic screen policy")


def machine():
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as root:
        folder = Path(root) / "cloud-fixture"
        folder.mkdir(mode=0o755)
        path = folder / "cloud-machine.json"
        uid = folder.stat().st_uid

        def expect(enabled, user="user", owner=uid):
            cfg = dict(synthetic_machine=dict(user=user, owner=owner),
                       synthetic_integrations=dict(gateway="http://127.0.0.1:8124"))
            requests = [dict(op="screen", config=cfg), dict(op="screen", config=dict(cfg, screen=False)),
                        dict(op="prepare", config=cfg, attempt=dict(integrations=dict(gateway=True)))]
            output = subprocess.run([binary, "--integrations"], cwd=root, capture_output=True, text=True,
                                    env=dict(HOME=root, TICO_SYNTHETIC="1"), timeout=5, check=True,
                                    input="".join(json.dumps(req) + "\n" for req in requests))
            default, explicit, prepared = map(json.loads, output.stdout.splitlines())
            check(default["screen"] == enabled and not explicit["screen"], "screen marker precedence")
            check(("gateway_unavailable" not in prepared["problems"]) == enabled, "fixture trust group")

        expect(False)
        path.write_text('{"user":"fixture"}')
        path.chmod(0o644)
        expect(True, "fixture")
        expect(False)
        expect(False, "")
        expect(False, "fixture", uid + 1)
        for raw in ["{}", '{"user":""}']:
            path.write_text(raw)
            expect(True)
        for raw in ['["user"]', 'garbled', " " * 4097 + "{}"]:
            path.write_text(raw)
            expect(False)
        path.write_text("{}")
        path.chmod(0o666)
        expect(False)
        path.chmod(0o644)
        folder.chmod(0o777)
        expect(False)
        folder.chmod(0o755)
        path.rename(folder / "saved")
        path.symlink_to("saved")
        expect(False)
        path.unlink()
        os.mkfifo(path)
        expect(False)
        path.unlink()
        (folder / "saved").rename(path)
        folder.rename(Path(root) / "other")
        folder.symlink_to("other", target_is_directory=True)
        expect(False)
    print("PASS synthetic machine marker, screen override and gateway preparation")


def search():
    def proc(pid, args, **fields):
        return dict(dict(pid=pid, ppid=10, start=pid, argv=args.split()), **fields)

    procs = [
        proc(10, "parent", ppid=1),
        proc(11, "find / -name item"),
        proc(12, "grep -r value /work"),
        proc(13, "rg --files /work/agents/"),
        proc(14, "find / -maxdepth 2 -name item"),
        proc(15, "rg --files /work/agents/case"),
        proc(16, "find /", ppid=1),
        proc(17, "find /", ppid=1, sid=17),
        proc(18, "find /", zombie=True),
        proc(19, "grep value /work"),
    ]
    def poll(t, psi, rows):
        return dict(at_ms=t, io_psi=psi, processes=rows)

    changed = [dict(p, start=1000) if p["pid"] == 13 else p for p in procs]
    samples = [poll(0, 30, procs), poll(20000, 19, procs), poll(40000, 20, procs),
               poll(40001, 20, procs), poll(60000, 30, changed)]
    answer = integration("search", runner=1, workspace="/work/agents", samples=samples)
    check([a["pid"] for a in answer["candidates"]] == [11, 12, 17], "search pressure sampling")
    print("PASS synthetic search candidates")


def relays():
    def op(verb, generation=1, **extra):
        return dict(op=verb, generation=generation, **extra)

    base = "http://127.0.0.1:8300"
    request = op("call", method="POST", path="/chat/completions", status=200, chunks=["ab", "é"])
    actions = [op("lend"), request, op("pause"), request, op("resume"), dict(request, status=302),
               dict(request, method="GET"), op("release"), request, op("lend", 2), request]
    report = integration("relay", kind="gateway", isolated=True, endpoint=base, actions=actions)
    rows = report["results"]
    check(rows[1]["bytes"] == 4 and not rows[3]["ok"], "stream and pause")
    check(rows[5]["code"] == "redirect_refused" and rows[6]["code"] == "refused", "route filters")
    check(rows[8]["code"] == rows[10]["code"] == "stale_lease", "lease rotation")
    for name, target, denied in [
        ("tool", dict(request, path="/api/v2/tool-proxy/demo"), dict(request, path="/api/v2/other")),
        ("tool", dict(request, path="/api/v2/tool-proxy/sub/item"), dict(request, path="/api/v2/tool-proxy//bad")),
        ("browser_exit", dict(request, shared=True, allowed=True, port=443, host="example.invalid"),
         dict(request, shared=True, allowed=True, port=22)),
    ]:
        output = integration("relay", kind=name, endpoint=base, actions=[op("lend"), target, denied])
        check(output["results"][1]["ok"] and not output["results"][2]["ok"], "restricted relay")
    ssrf = integration("relay", kind="browser_exit", endpoint=base, actions=[
        op("lend"),
        dict(request, shared=True, allowed=True, port=443, host="169.254.169.254"),
        dict(request, shared=True, allowed=True, port=443, host="localhost"),
    ])
    check([r["code"] for r in ssrf["results"][1:]] == ["host_refused", "host_refused"], "browser exit host guard")
    guarded = integration("relay", kind="gateway", isolated=True, endpoint=base, max_bytes=4, actions=[
        op("lend", expires_at_ms=500),
        dict(request, at_ms=100, path="/v1/messages", chunks=["ab", "cd"]),
        dict(request, at_ms=100, path="/v1/responses", chunks=["abcde"]),
        dict(request, at_ms=100, headers={"Authorization": "Bearer forged"}),
        dict(request, at_ms=500),
    ])
    check(guarded["results"][1]["bytes"] == 4, "gateway v1 route")
    check([r["code"] for r in guarded["results"][2:]] == [
        "response_too_large", "header_refused", "lease_expired"], "gateway bounds and expiry")
    print("PASS synthetic relay decisions")


def prepare():
    url = "http://127.0.0.1:8123/mcp"
    setup = dict(synthetic_integrations=dict(browser=url, gateway=url, isolated=False))
    result = integration("prepare", config=setup, attempt=dict(integrations=dict(browser=True, gateway=True)))
    check(result["problems"] == ["gateway_unavailable"], "gateway isolation required")
    server = result["mcp_servers"][0]
    server.update(env="EXAMPLE", headers=dict(Authorization="Bearer \u0024{EXAMPLE}"))
    bad = dict(server, name="unavailable", url="https://example.invalid")
    for provider in ("claude", "pi", "codex"):
        opened = dict(op="open", provider=provider, mcp_servers=[server, bad])
        turn = dict(op="turn", prompt="fixture")
        ack = {"op": "in", "frame": dict(id=1, result={})}
        rows = call(binary, "--provider", opened, turn, ack)
        spawn = rows[1][0]
        if provider == "claude":
            args = spawn["args"]
            settings = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]
        elif provider == "codex":
            settings = rows[2][-1]["frame"]["params"]["config"]["mcp_servers"]
            check(settings["fixture_browser"]["bearer_token_env_var"] == "EXAMPLE", "header placeholder")
        else:
            settings = spawn["mcp"]["mcpServers"]
            check(settings["fixture_browser"]["exposure"] == "deferred", "deferred discovery")
        check(list(settings) == ["fixture_browser"], "bound MCP servers")
    print("PASS MCP transport preparation")


class FixtureRelay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, row))
        status = {"gateway": 200, "browser_exit": 503, "tool": 302}[row["kind"]]
        body = json.dumps({"chunks": ["hé", "llo"]}).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/forbidden")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def relay_handoff():
    with HTTPServer(("127.0.0.1", 0), FixtureRelay) as server:
        server.calls = []
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            for kind, fields in [
                ("gateway", dict(method="POST", path="/chat/completions")),
                ("tool", dict(method="GET", path="/api/v2/tool-proxy/demo")),
                ("browser_exit", dict(port=443, shared=True, allowed=True)),
            ]:
                target = dict(op="call", generation=1, extra="marker", **fields)
                actions = [dict(op="lend", generation=1), target, dict(op="release", generation=1), target]
                response = integration("relay", kind=kind, isolated=True, actions=actions,
                                       fixture_handoff=True, endpoint=f"http://127.0.0.1:{server.server_port}")
                result = response["results"][1]
                if kind == "gateway":
                    check(result.get("bytes") == 6, "gateway handoff")
                else:
                    expected = "redirect_refused" if kind == "tool" else "upstream_failed"
                    check(result.get("code") == expected, "relay response status")
                check(response["results"][3].get("code") == "stale_lease", "released endpoint")
        finally:
            server.shutdown()
        check(len(server.calls) == 3 and all(path == "/api/v2/fixture-relay" for path, _ in server.calls),
              "network request beyond fixture boundary")
        check("marker" not in json.dumps(server.calls), "unexpected handoff field")
    print("PASS loopback fixture handoff, redirect and revocation")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    browser()
    screen()
    machine()
    search()
    relays()
    relay_handoff()
    prepare()
