"""Synthetic service scheduling and a supervised loopback exercise."""
import base64
import hashlib
import io
import json
import tarfile
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
assert __debug__
jid = "fd2da375-627a-4ef7-a7bc-b990ac3f4141"
stamp = "2026-08-12T05:00:00Z"
job = dict(id=jid, assigned_at=stamp, command="test-only", memory_gb=1, hours=2)
listed = dict(id=jid, assigned_at=stamp, stop=False)
config = dict(runner_id="sim", projects_dir="bots", watcher_redactions=["SYNTHETIC_MARK"],
              grants={"demo": ["DEMO_VAR"]},
              runtimes={"codex": dict(installed=True, authenticated="missing",
                                       profiles={"named": {"authenticated": "ready"}}),
                        "antigravity": dict(installed=True, authenticated="missing")})
assignment = dict(state="active", runner_id="sim", bot="demo", profile="named",
                  config=dict(runtime="codex", model="fixture"))
rewrite = dict(id="fixture", system="rewrite", source='{"message":"demo"}', model="claude-haiku-5-5",
               subscription=dict(synthetic=True, runtime="claude", kind="claude_token"))
manifest = """
name: demo
forward_to: ["Test@example.test", "TEST@example.test"]
watchers:
  - name: queue
    run: software/demo.py --kind 'a b'
    every: 2m
    timeout: 3s
access:
  - service: board
    env: DEMO_VAR
    can: read
    ad_token: ignored
    channels: [one, two]
    mcp: {url: https://example.test/mcp, transport: sse}
  - service: invalid
    mcp: {url: http://example.test/mcp}
"""


def fixture(root):
    repo = root / "bots" / "bot-demo"
    (repo / "software").mkdir(parents=True)
    (repo / "software" / "demo.py").touch()
    (repo / "AGENT.md").write_text("synthetic agent")
    (repo / "employee.yaml").write_text(manifest)
    return repo


def event(op, id="", **values):
    return dict(op=op, id=id, **values)


def tick(ms=0):
    return event("tick", at_ms=ms)


def answer(tag, body, status=200, child="svc-job-1"):
    return event("answer", child, tag=tag, status=status, body=body)


def run(root, events, settings=config, bots=()):
    req = dict(events=events, config=settings, assignments=bots)
    process = subprocess.run(
        [binary, "--services"], cwd=root, env={"TICO_SYNTHETIC": "1", "HOME": str(root)},
        input=json.dumps(req) + "\n", text=True, capture_output=True, timeout=20, check=True,
    )
    result = json.loads(process.stdout)
    assert len(result["states"]) == len(events)
    return result


def shared_poll(root):
    rows = run(root, [tick(), answer("claude", dict(inbox_rewrites=True), child="svc-auth-poll"), tick()],
               dict(config, synthetic_inbox=True, synthetic_accounts=True))["states"]
    calls = [a for row in rows for a in row["actions"] if a["op"] == "http"]
    assert sum(a["path"] == "runner-claude-logins" for a in calls) == 1
    assert any(a["path"] == "runner-inbox-rewrites/claim" for a in calls)


def readiness(root):
    shared_poll(root)
    second = dict(assignment, bot="bot2", profile="", config=dict(runtime="antigravity", model="gemini-4-hydrogen"),
                  subscriptions=dict(antigravity="synthetic-plan"))
    other = root / "bots" / "emp-bot2"
    other.mkdir()
    (other / "AGENTS.md").touch()
    (other / "bot.yaml").write_text("runtime: gemini\nharness: antigravity\nmodel: gemini-3.8-flash")
    view = run(root, [], bots=[assignment, second])["readiness"]
    assert view["bots"]["demo"]["ready"] and view["bots"]["bot2"]["ready"]
    assert "profiles" not in view["runtimes"]["codex"]
    demo = view["bots"]["demo"]
    assert demo["mail_request"]["forward_to"] == ["test@example.test"]
    board, invalid = demo["tools"]
    assert board["scope"] == {"channels": ["one", "two"]} and board["held"]
    assert board["mcp"]["status"] == "unchecked"
    assert board["can"] == ["read"] and "problem" in invalid
    assert demo["warnings"] and "ignored" not in json.dumps(view)
    (other / "bot.yaml").write_text("runtime: codex")
    second["subscriptions"] = {}
    row = run(root, [], bots=[second])["readiness"]["bots"]["bot2"]
    assert not row["configuration_valid"] and not row["ready"] and row["sign_in"] == "missing"
    print("Services readiness, access, mail and legacy manifest cases passed")


def versions(root):
    policy = dict(minimum="2.1.74", broken=[">=2.1.200  <2.1.204", "2.1.199"],
                  managed=True, latest="2.1.203",
                  listed=["2.1.205", "2.1.198", "2.1.199", "2.1.198-beta", "2.1.70", "2.1.201"])
    request = event("release", runtime="claude", **policy)
    versions = ["2.1.73", "2.1.74", "2.1.199", "2.1.200", "2.1.203", "2.1.204"]
    events = [dict(request, version=v) for v in versions]
    events.extend(dict(request, broken=[rule]) for rule in ["", "~2.1.0", ">=2.1.0-beta", "2.1", "2.x.0"])
    settings = dict(config, runtimes=dict(claude=dict(installed=True, version="2.1.198", authenticated="rejected")),
                    harness_versions=dict(claude=policy))
    view = run(root, events, settings)
    rows = [state["actions"][0] for state in view["states"]]
    assert "older" in rows[0]["detail"] and rows[1]["held"] and rows[1]["fallback"] == "2.1.198"
    assert all("known-broken" in row["detail"] for row in rows[2:5])
    assert not rows[5]["detail"] and all(row is None for row in rows[6:])
    cli = view["readiness"]["harnesses"]["claude-code"]
    assert not cli["update_available"] and cli["authenticated"] == "failed" and cli["managed"]
    assert "held back" in cli["detail"]
    probe = settings["runtimes"]["claude"]
    probe["commands"] = [dict(name="?"), dict(name="ag", kind="invalid", hidden="drop", help="h" * 800,
                                               sub=["two", 3]), *[dict(name=f"test-{n}") for n in range(100)]]
    probe.update(goals="yes", models=[None, "", "m" * 300] * 60, detail="d" * 1000, version="v" * 120)
    report = run(root, [], settings)["readiness"]
    projected = report["runtimes"]["claude"]
    assert len(projected["commands"]) == 30 and "goals" not in projected
    assert projected["commands"][0] == dict(name="ag", help="h" * 300, sub=["two"])
    assert projected["commands"] == report["harnesses"]["claude-code"]["commands"]
    assert projected["models"] == ["m" * 200] * 50
    assert len(projected["version"]) == 100 and len(projected["detail"]) == 500


def harness_schedule(root):
    settings = dict(config, synthetic_harness=True, synthetic_gateway=True,
                    harness_versions=dict(claude=dict(policy="off")))
    notify = event("harness_hint", live=True, pushed=True)
    defaults = answer("config", dict(default_runtime="pi", gateway_runtime="claude"), child="svc-harness")
    rows = run(root, [notify, tick(), defaults, tick(60_000), event("readiness"),
                      tick(300_000), defaults, dict(notify, config=True), tick(300_001)], settings)["states"]
    assert rows[1]["actions"][0]["path"] == "config" and not rows[3]["actions"]
    policy = rows[4]["actions"][0]["harnesses"]
    assert policy["pi"]["wanted"] and not policy["claude-code"]["wanted"]
    assert rows[5]["actions"] == rows[8]["actions"] == rows[1]["actions"]
    spec = dict(runtime="codex", task_model=dict(runtime="antigravity", model="synthetic"),
                fallback=dict(harness="claude", model="synthetic"), shared_from="base")
    bot = dict(assignment, config=spec)
    view = run(root, [notify, tick(), defaults, tick(1),
                      answer("assignments", [assignment], child="svc-harness"), event("readiness")],
               settings, [bot])
    required = view["readiness"]["harnesses"]
    assert all(required[key]["wanted"] for key in ("codex", "antigravity", "claude-code"))
    assert not required["pi"]["wanted"]
    assert view["states"][3]["actions"][0]["path"] == "runners/assignments"
    assert not view["states"][5]["actions"][0]["harnesses"]["claude-code"]["wanted"]
    print("Services harness default, assignment sharing and branch reread passed")


def harness_labels(root):
    policy = dict(managed=True, latest="2.1.380")
    cli = dict(installed=True, version="2.1.360", authenticated="ready")
    settings = dict(config, synthetic_harness=True, harness_versions=dict(claude=policy),
                    runtimes=dict(claude=cli))
    active = event("harness_activity", running=["claude"])
    idle = event("harness_activity")
    view = event("readiness")
    pin = dict(id="lock", synthetic=True, action="pin", harness="claude-code")
    owner = "svc-harness-actions"

    def reports(events, fixture=settings, bots=()):
        rows = run(root, events, settings=fixture, bots=bots)["states"]
        snapshots = [row["actions"][0]["harnesses"] for op, row in zip(events, rows) if op == view]
        messages = [a["body"]["state"] for row in rows for a in row["actions"]
                    if a.get("id") == owner and a.get("tag", "").startswith("report-")]
        return snapshots, messages

    def action(row):
        return answer("actions", dict(actions=[row, row, dict(row, id="skip", synthetic=False)],
                                      choices={"claude-code": False, "pi": True}), child=owner)

    def versions(rows):
        return [r["claude-code"]["version"] for r in rows]

    # Labels wait for a pending claim or any unknown host. An active Claude
    # turn keeps the automatic change warm for an hour after it ends.
    rows, _ = reports([dict(idle, pending=True), tick(), view, dict(active, running=["unknown"]),
                       tick(1), view, idle, tick(2), view])
    assert versions(rows) == ["2.1.360", "2.1.360", "2.1.380"]
    rows, _ = reports([active, tick(), dict(idle, at_ms=1000), tick(3600999), view, tick(3601000), view])
    assert versions(rows) == ["2.1.360", "2.1.380"]
    assert rows[0]["claude-code"]["state"] == "updating"
    rows, _ = reports([active, tick(), tick(172800000), view, dict(idle, at_ms=172800001),
                       tick(172800001), view])
    assert versions(rows) == ["2.1.360", "2.1.380"]

    bot = dict(assignment, config=dict(runtime="pi", task_model=dict(runtime="claude", model="demo")))
    unpin = dict(pin, id="release", action="unpin")
    rows, messages = reports([active, tick(), action(pin), tick(1), view,
        answer("report-lock", {}, 503, owner), tick(2000), tick(2001), answer("report-lock", {}, child=owner),
        idle, tick(3602000), view, action(unpin), tick(3602001), view], bots=[bot])
    assert messages == ["done", "done", "done"]
    assert versions(rows) == ["2.1.360", "2.1.360", "2.1.380"]
    assert rows[0]["claude-code"]["wanted"] and rows[0]["claude-code"]["pin"] == "2.1.360"
    assert rows[0]["claude-code"]["state"] == "idle" and not rows[-1]["claude-code"]["pinned"]
    update = dict(pin, id="change", action="update")
    rows, messages = reports([active, tick(), action(update), tick(1), view,
        answer("report-change", {}, child=owner), dict(idle, at_ms=2), tick(2), view])
    assert messages == ["running", "done"] and versions(rows) == ["2.1.360", "2.1.380"]
    unmanaged = dict(settings, harness_versions=dict(claude=dict(policy, managed=False)))
    rows, messages = reports([tick(), action(update), tick(1), view], unmanaged)
    assert messages == ["failed"] and versions(rows) == ["2.1.360"]
    assert rows[0]["claude-code"]["source"] == "path" and rows[0]["pi"]["wanted"]
    held = dict(settings, harness_versions=dict(claude=dict(policy, broken=["2.1.380"])))
    rows, _ = reports([tick(), view], held)
    assert versions(rows) == ["2.1.360"] and "held back" in rows[0]["claude-code"]["detail"]

    # Late claims and fresh assignments must be accounted for at the
    # moment an optional harness would be taken out of readiness.
    choice = answer("actions", dict(choices={"claude-code": False}), child=owner)
    pinned = dict(settings, harness_versions=dict(claude=dict(policy, policy="pinned", pin=cli["version"])))
    waiting = [tick(), dict(idle, pending=True), choice, tick(1), view,
               active, tick(2), view, idle, tick(3), view]
    rows, _ = reports(waiting, pinned)
    assert versions(rows) == ["2.1.360", "2.1.360", ""]
    assert not rows[-1]["claude-code"]["installed"] and not rows[-1]["claude-code"]["source"]
    rows, _ = reports(waiting, pinned, [bot])
    assert all(row["claude-code"]["installed"] for row in rows)
    rows, _ = reports([tick(), dict(idle, pending=True), choice, tick(1), view,
                       answer("config", {}, child="svc-harness"), tick(2),
                       answer("assignments", [bot], child="svc-harness"), idle, tick(3), view], pinned)
    assert versions(rows) == ["2.1.360", "2.1.360"] and rows[-1]["claude-code"]["wanted"]

    observations = dict(managed=True, owned=True, fixture_checks=[None, "2.1.380", "2.1.400"])
    managed = dict(settings, harness_versions=dict(claude=observations))
    rows, _ = reports([tick(), view, tick(1799999), view, tick(1800000), view,
                       tick(88199999), view, tick(88200000), view], managed)
    assert versions(rows) == ["2.1.360", "2.1.360", "2.1.380", "2.1.380", "2.1.400"]
    assert [r["claude-code"]["state"] for r in rows] == ["failed", "failed", "idle", "idle", "idle"]
    print("Synthetic harness versions waited for idle and accepted only scoped owner actions")


def mcp_probes(root):
    folder = root / "bots" / "bot-checks"
    folder.mkdir()
    (folder / "AGENTS.md").write_text("test")
    tools = []
    labels = ["login", "redirect", "failed", "vault", "manual"]
    for label in labels:
        block = dict(url=f"https://example.test/{label}", transport="http")
        if label in ("vault", "manual"):
            block["headers"] = {"X-Key": "$" + "{EXAMPLE}"}
        tools.append(dict(service=label, env="EXAMPLE", mcp=block, vault="hub" if label == "vault" else ""))
    (folder / "bot.yaml").write_text("tools: " + json.dumps(tools))
    settings = dict(config, synthetic_integrations=dict(mcp_probes={name: name for name in labels}))
    fixture = dict(assignment, bot="checks")
    events = [tick()]
    for index, status in enumerate((401, 302, 503, 403), 1):
        child = f"svc-mcp-{index}"
        events.extend([event("in", child, line=json.dumps(dict(synthetic=True, status=status))),
                       event("exit", child, code=0)])
    events.extend([event("readiness"), tick(299999), tick(300000), tick(304000)])
    rows = run(root, events, settings, [fixture])["states"]
    assert [a["args"] for a in rows[0]["actions"]] == [[name, "http"] for name in labels[:4]]
    checked = rows[-4]["actions"][0]["bots"]["checks"]["tools"]
    assert [item["mcp"]["status"] for item in checked] == [
        "auth_failed", "reachable", "unreachable", "reachable", "unchecked"]
    assert not rows[-3]["actions"] and len(rows[-2]["actions"]) == 4
    assert [a["signal"] for a in rows[-1]["actions"]] == ["KILL"] * 4
    print("Services synthetic MCP statuses, placeholder isolation, expiry and deadlines passed")


def summary(root):
    machine = dict(installed=True, authenticated="ready", synthetic=True,
                   account=dict(type="chatgpt", email="own@example.test"),
                   key=dict(name="DEMO_API_KEY", source="computer"),
                   rateLimits=dict(primary=dict(usedPercent=17, resetsAt=420, windowDurationMins=10080)))
    machine["profiles"] = dict(team=dict(authenticated="missing"))
    settings = dict(config, synthetic_accounts=True, runtimes=dict(codex=machine),
                    profiles=dict(team=dict(dir="profiles/team")))
    personal = dict(assignment, profile="")
    team = dict(assignment, bot="relationship-worker", profile="team")
    def check(*bots):
        report = run(root, [], settings, bots)["readiness"]
        return report["runtimes"]["codex"], report["bots"]
    runtime, bots = check(personal, team)
    assert runtime["authenticated"] == "missing" and "team" in runtime["detail"]
    assert runtime["weekly"]["used_percent"] == 17 and "account" not in runtime
    assert runtime["key"] == machine["key"]
    assert bots["demo"]["ready"] and not bots["relationship-worker"]["ready"]
    runtime, _ = check(team)
    assert "weekly" not in runtime and "profiles" not in runtime and "key" not in runtime
    runtime, _ = check(personal)
    assert runtime["account"]["email"] == "own@example.test"
    settings.update(default_profile="team", features=dict(computer_logins_v1=True))
    machine["profiles"]["team"] = dict(authenticated="ready", synthetic=True,
        account=dict(type="chatgpt", email="team@example.test"),
        rateLimits=dict(primary=dict(usedPercent=28, resetsAt=420, windowDurationMins=10080)))
    runtime, _ = check(dict(team, computer_logins_v1=True))
    assert runtime["weekly"]["used_percent"] == 28 and runtime["account"]["email"] == "team@example.test"
    print("Services runtime priority, named login and usage separation passed")


def extra_checks(root):
    repo = root / "bots" / "bot-reviewed"
    (repo / ".claude").mkdir(parents=True)
    deny = ["Bash(gh pr merge:*)", "Bash(git push --force)", "Read(omit-this)"]
    (repo / ".claude/settings.json").write_text(json.dumps(dict(permissions=dict(deny=deny))))
    rules = repo / "AGENTS.md"
    rules.write_text("Never use `gh pr merge`. Once accepted, run `gh pr merge --squash`.")
    bot = dict(assignment, profile="", bot="reviewed", config=dict(runtime="claude"))
    other = dict(bot, bot="relationship-worker")
    probe = dict(installed=True, synthetic=True, authenticated="ready", loggedIn=True,
                 email="fixture@example.test", account={"omit-this": True})
    settings = dict(config, synthetic_accounts=True, runtimes=dict(claude=probe))
    ready = run(root, [], settings, [bot, other])["readiness"]
    assert ready["bots"]["relationship-worker"]["ready"]
    assert "omit-this" not in json.dumps(ready)
    warnings = ready["bots"]["reviewed"]["warnings"]
    assert len(warnings) == 2 and "gh pr merge" in warnings[0] and "git push" in warnings[1]
    rules.write_text("Never run `gh pr merge`. The settings deny `gh pr merge`.")
    rows = run(root, [], settings, [bot])["readiness"]["bots"]
    assert len(rows["reviewed"]["warnings"]) == 1
    probe["authenticated"] = "missing"
    view = run(root, [], settings, [bot])["readiness"]
    assert "account" not in view["runtimes"]["claude"] and not view["bots"]["reviewed"]["warnings"]
    assert not view["bots"]["reviewed"]["ready"]
    pi = dict(bot, config=dict(runtime="pi", api_key_env="FAKE_API_KEY"))
    sibling = dict(pi, bot="relationship-worker")
    settings = dict(config, runtimes=dict(pi=dict(installed=True)), grants={"reviewed": ["FAKE_API_KEY"]})
    rows = run(root, [], settings, [pi, sibling])["readiness"]["bots"]
    assert rows["reviewed"]["ready"] and not rows["relationship-worker"]["ready"]
    settings["grants"]["relationship-worker"] = ["FAKE_API_KEY"]
    settings["rejected"] = {"reviewed": True}
    rows = run(root, [], settings, [pi, sibling])["readiness"]["bots"]
    assert not rows["reviewed"]["ready"] and rows["relationship-worker"]["ready"]
    # A full heartbeat defers general instructions. Mail keeps its own cap.
    bots = [dict(assignment, bot=f"mail-{i}", mail_agent=True) for i in range(22)]
    page = run(root, [event("instructions")], dict(config, heartbeat_bytes=1_800_000), bots)
    body = page["states"][0]["actions"][0]
    assert not body["agent_instructions"] and len(body["mail_agent_instructions"]) == 20 and body["more"]


def declarations(root, repo):
    original = (repo / "employee.yaml").read_text()
    (repo / "bot.yaml").write_text(original + """
  - service: Tico
    env: MISSING_VAR
    mcp:
      url: https://missing.example.test/mcp
      headers: {Authorization: "Bearer ${MISSING_VAR}"}
  - service: Tico
    env: DEMO_VAR
    mcp:
      url: https://second.example.test/mcp
      headers: {Authorization: "Bearer ${DEMO_VAR}"}
""")
    granted = dict(service="Tico", env="MISSING_VAR", url="https://missing.example.test/mcp")
    options = dict(config, mcp_grants={"demo": [granted, granted]})
    rows = run(root, [
        event("mcp", assignment=assignment), event("instructions"), event("instructions"),
        event("accepted"), event("instructions"),
    ], settings=options, bots=[dict(assignment, mail_agent=True)])["states"]
    connections = rows[0]["actions"][0]
    assert [s["name"] for s in connections["servers"]] == ["tico_2", "tico_3"]
    assert len(connections["problems"]) == 1 and "unsupported" in connections["problems"][0]
    assert rows[1]["actions"] == rows[2]["actions"]
    assert rows[1]["actions"][0]["agent_instructions"] == {"demo": "synthetic agent"}
    assert not rows[4]["actions"][0]["agent_instructions"]
    assert rows[4]["actions"][0]["mail_agent_instructions"] == {"demo": "synthetic agent"}
    (repo / "bot.yaml").unlink()
    print("Services MCP filtering, deduplication and acknowledged instruction paging passed")


def proxy_routes(root, repo):
    hub = "http://127.0.0.1:18443"
    upstream = "http://127.0.0.1:18444/v1"
    destination = "http://127.0.0.1:18445/api/v2/tool-proxy/board"
    proxy = dict(env="DEMO_VAR", base=upstream + "/", url=destination)
    route = hub + "/api/v2/tool-proxy/board/mcp"
    (repo / "bot.yaml").write_text("""
name: demo
access:
  - service: board
    env: DEMO_VAR
    vault: hub
    mcp:
      url: http://127.0.0.1:18444/v1/mcp
      headers: {Authorization: "Bearer ${DEMO_VAR}"}
""")

    def project(proxies=(), grants=(), url=hub, held=True):
        settings = dict(config, url=url, mcp_proxies=dict(demo=proxies), mcp_grants=dict(demo=grants))
        if not held:
            settings["grants"] = {}
        row = run(root, [event("mcp", assignment=assignment)], settings)["states"][0]
        return row["actions"][0]

    def accepted(result, name):
        assert not result["problems"] and len(result["servers"]) == 1
        server = result["servers"][0]
        assert server["url"] == route and server["name"] == name
        assert server["headers"] == dict(Authorization="Bearer ${DEMO_VAR}")

    def rejected(result):
        assert not result["servers"] and len(result["problems"]) == 1

    accepted(project([proxy]), "board")
    for base in ["", upstream[:-1], upstream + "2", upstream.replace("18444", "18445")]:
        rejected(project([dict(proxy, base=base)]))
    for url in [destination + "/..", destination + "/%2e", hub + "/other",
                "http://127.0.0.1:80/api/v2/tool-proxy/board", "https://example.test/api/v2/tool-proxy/board"]:
        rejected(project([dict(proxy, url=url)]))
    rejected(project([proxy], url=hub + "/nested"))
    rejected(project([proxy], held=False))
    grant = dict(proxied=True, tool="Alternate", url=destination + "/mcp", upstream=upstream + "/mcp",
                 env="DEMO_VAR", headers=dict(Authorization="Bearer ${DEMO_VAR}"))
    accepted(project(grants=[grant, grant]), "alternate")
    accepted(project([proxy], [grant]), "board")
    rejected(project(grants=[grant], held=False))
    (repo / "bot.yaml").unlink()
    print("Fixture MCP proxy routes stayed on loopback and preserved one connection per upstream")


def watchers(root):
    key = "svc-watch-1"
    rows = run(root, [
        tick(), event("in", key, line="log SYNTHETIC_MARK"),
        event("in", key, line='tico-event {"key":"1","op":"task","incident":true,"extra":42}'),
        event("in", key, line="tico-event {}"), tick(3_000), event("exit", key, code=-9),
        tick(3_100), tick(120_000), answer("watcher", {}, 500, key), tick(150_000),
    ], bots=[assignment])["states"]
    assert rows[0]["actions"][0]["args"] == ["software/demo.py", "--kind", "a b"]
    assert rows[4]["actions"][0]["signal"] == "KILL"
    body = rows[6]["actions"][0]["body"]
    assert body["timed_out"] and body["exit"] == -9
    assert body["events"] == [dict(key="1", op="task", incident=True)]
    assert body["output"] == "log [redacted]\ntico-event {}"
    assert not rows[7]["actions"] and rows[9]["actions"][0]["id"] == "svc-watch-2"
    skip = dict(assignment, onboarding_state="needs_setup")
    assert not run(root, [tick()], bots=[skip])["states"][0]["actions"]
    cursor = root / "bots" / "bot-demo" / ".state" / "queue" / "cursor"
    cursor.symlink_to(root / "bots" / "bot-demo" / "AGENT.md")
    assert not run(root, [tick()], bots=[assignment])["states"][0]["actions"]
    cursor.unlink()
    print("Services watcher schedule, timeout, event validation and redaction passed")


def archive(name="payload.txt", data=b"fixture", mode="w:gz", kind=tarfile.REGTYPE):
    data_file = io.BytesIO()
    with tarfile.open(fileobj=data_file, mode=mode, format=tarfile.USTAR_FORMAT) as package:
        info = tarfile.TarInfo(name)
        info.type = kind
        if kind == tarfile.SYMTYPE:
            info.linkname = "another"
        else:
            info.size = len(data)
        package.addfile(info, io.BytesIO(data))
    return base64.b64encode(data_file.getvalue()).decode()


def archives(root):
    for payload in (archive("../../../escape"), archive(kind=tarfile.SYMTYPE), archive(".git/config"),
                    "invalid", archive()[:-8] + "AAAAAAAA"):
        spec = dict(job, files_base64=payload)
        rows = run(root, [event("beat", compute_jobs=[listed]), tick(), answer("fetch", spec), tick(),
                          answer("end", {})])["states"]
        assert rows[3]["actions"][0]["body"]["state"] == "failed"
        assert not (root / "escape").exists()
    for mode in ("w", "w:gz"):
        data = bytes(range(256)) * 128
        spec = dict(job, files_base64=archive("nested/one", data, mode))
        begin = [event("beat", compute_jobs=[listed]), tick(), answer("fetch", spec), tick()]
        row = run(root, begin)["states"][-1]
        assert row["actions"][0]["tag"] == "start"
        assert (root / "jobs" / jid / "work/nested/one").read_bytes() == data
        # Reopen the existing folder. An already unpacked assignment keeps its files.
        run(root, [*begin, answer("start", dict(stop=True)), tick(), answer("end", {})])
    print("Services tar, gzip, path and symlink cases passed")


def jobs(root):
    begin = [event("beat", compute_jobs=[listed]), tick(), answer("fetch", job), tick(),
             answer("start", dict(stop=False)), tick()]
    rows = run(root, begin)["states"]
    assert rows[1]["actions"][0]["path"] == f"runners/compute/{jid}"
    assert rows[3]["actions"][0]["body"]["starting"] and rows[3]["holds_restart"]
    assert rows[5]["actions"][0]["provider"] == "job"
    # Reopen the on-disk start record in a new runner process.
    rows = run(root, begin[:4])["states"]
    receipt = rows[-1]["actions"][0]
    assert receipt["body"]["failure_kind"] == "runner_restart"
    assert uuid.UUID(receipt["key"]).version == 4
    assert json.loads((root / "job-records" / f"{jid}.json").read_text())["key"] == receipt["key"]
    rows = run(root, [*begin[:4], answer("end", {}, 503), tick(59_999), tick(60_000),
                      answer("end", {}, 200), tick(60_001)])["states"]
    assert rows[3]["actions"][0] == receipt and rows[6]["actions"][0] == receipt
    assert not rows[5]["actions"] and not rows[-1]["busy"]
    assert not (root / "jobs" / jid).exists()
    assert not (root / "job-records" / f"{jid}.json").exists()
    rows = run(root, [*begin, event("in", "svc-job-1", line="sample"),
                      tick(60_000), event("exit", "svc-job-1", code=0), tick(61_000),
                      answer("end", {}), tick(61_001)])["states"]
    assert rows[7]["actions"][0]["body"]["log"] == "sample"
    assert rows[9]["actions"][0]["body"]["state"] == "done"
    assert not rows[9]["holds_restart"]
    limited = dict(config, job_usage={jid: {"memory": 2**31}})
    rows = run(root, [*begin, tick(1_000), event("exit", "svc-job-1", code=-9), tick(1_001),
                      answer("end", {})], settings=limited)["states"]
    assert rows[6]["actions"][0]["signal"] == "KILL"
    assert rows[8]["actions"][0]["body"]["reason"] == "Memory limit exceeded"
    linked = root / "unrelated"
    linked.write_text("preserve")
    record = root / "job-records" / f"{jid}.json"
    record.hardlink_to(linked)
    rows = run(root, [*begin[:4], answer("end", {})])["states"]
    assert rows[3]["actions"][0]["body"]["failure_kind"] == "runner_restart"
    assert linked.read_text() == "preserve" and not record.exists()
    # A close between a start request and its response preserves the hold.
    rows = run(root, [*begin[:4], event("close", closed=True), *begin[4:],
                      event("exit", "svc-job-1", code=0), tick(), answer("end", {})])["states"]
    assert rows[6]["holds_restart"] and rows[6]["actions"][0]["provider"] == "job"
    assert not rows[8]["holds_restart"] and rows[8]["actions"][0]["tag"] == "end"
    print("Services durable job assignment, interrupted run, log, limit and receipt retry passed")


def pressure(root):
    other = "862b32a1-4716-4cc8-b78e-8ffeb35ef853"
    second = dict(job, id=other, disk_gb=2, restartable=True)
    first = dict(job, disk_gb=1)
    low = dict(config, disk=dict(total_bytes=100 * 2**30, free_bytes=2**30),
               job_usage={jid: dict(disk=3 * 2**30), other: dict(disk=2**30)})
    begin = [
        event("beat", compute_jobs=[listed, dict(listed, id=other)]), tick(),
        answer("fetch", first), answer("fetch", second, child="svc-job-2"), tick(),
        answer("start", {}), answer("start", {}, child="svc-job-2"), tick(),
    ]
    states = run(root, [*begin, tick(5_000), tick(10_000), event("exit", "svc-job-1", code=-9),
                        tick(11_000), answer("end", {}), event("shutdown")], settings=low)["states"]
    assert len(states[7]["actions"]) == 2
    assert states[8]["actions"] == [dict(op="signal", id="svc-job-1", signal="KILL")]
    assert not states[9]["actions"]
    assert states[11]["actions"][0]["body"]["failure_kind"] == "disk_quota"
    # An authoritative empty job list reclaims stale state after a runner exit.
    run(root, [event("beat", compute_jobs=[])])
    assert not (root / "jobs" / other).exists()
    assert not (root / "job-records" / f"{other}.json").exists()
    closed = run(root, [*begin[:4], event("close", closed=True), tick(),
                        event("close", closed=False), tick(), event("shutdown")])["states"]
    assert [a["id"] for a in closed[5]["actions"]] == ["svc-job-2"]
    assert not closed[5]["holds_restart"]
    assert [a["id"] for a in closed[7]["actions"]] == ["svc-job-1"]
    assert closed[7]["holds_restart"]
    run(root, [event("beat", compute_jobs=[])])
    print("Services disk pressure, stale cleanup and admission barrier passed")


def probes(root):
    # The fake daemon supplies object listings and memory observations.
    # Real Docker is never run, queried or required.
    before = dict(kind="network", id="existing")
    plain = dict(work_bytes=2**32, objects=[before])
    docker = dict(plain, docker_access=True, docker_bytes=2**31, in_slice=True)
    options = dict(config, job_probe=docker, fake_docker=True)
    spec = dict(job, docker=True, restartable=True)
    begin = [event("beat", compute_jobs=[listed]), tick(), answer("fetch", spec), tick(),
             answer("start", dict(stop=False)), tick()]
    added = [before, dict(kind="container", id="job-owned", job=jid),
             dict(kind="network", id="from-compose", project="tico-" + jid),
             dict(kind="volume", id="unmarked"), dict(kind="container", id="probe", probe=True)]
    after = dict(docker, objects=added)
    view = run(root, [*begin, event("probe", job_probe=after), event("exit", "svc-job-1", code=0),
                      tick(), answer("end", {}), event("probe")], options)
    assert view["readiness"]["compute"]["docker"] and not view["readiness"]["compute"]["plain"]
    assert view["states"][6]["actions"][0]["residue"] == 0
    residue = view["states"][-1]["actions"][0]
    assert residue["residue"] == 1 and not residue["docker"]
    # A restart must preserve the residue gate, and it opens on a clean report.
    rows = run(root, [*begin[:4], event("probe", job_probe=docker), tick(10_000),
                      answer("start", dict(stop=True)), tick(10_001), answer("end", {})],
               dict(options, job_probe=after))["states"]
    assert not rows[3]["actions"] and rows[4]["actions"][0]["docker"]
    assert rows[5]["actions"][0]["tag"] == "start"
    rows = run(root, [event("close", closed=True), event("probe", job_probe=plain),
                      event("probe", job_probe=dict(docker, objects=None))], options)["states"]
    closed = rows[1]["actions"][0]
    assert closed["plain"] and not closed["docker"] and closed["closing"]
    assert not rows[2]["actions"][0]["docker"]
    # A restartable Docker job cannot be handed back until the old
    # assignment has been checked against a successful listing.
    assert run(root, begin, options)["states"][-1]["actions"][0]["provider"] == "job"
    rows = run(root, [*begin[:4], event("probe", job_probe=docker), tick(10_000),
                      answer("end", {})], dict(options, job_probe=dict(docker, objects=None)))["states"]
    assert not rows[3]["actions"]
    assert rows[5]["actions"][0]["body"]["failure_kind"] == "runner_restart"
    run(root, [event("beat", compute_jobs=[])])
    other = "862b32a1-4716-4cc8-b78e-8ffeb35ef853"
    rows = run(root, [
        event("beat", compute_jobs=[listed, dict(listed, id=other)]), tick(),
        answer("fetch", spec), answer("fetch", dict(spec, id=other), child="svc-job-2"), tick(),
        answer("start", {}), tick(), tick(1_500_000), event("exit", "svc-job-1", code=-9),
        tick(1_500_001), answer("start", dict(stop=True), child="svc-job-2"),
        tick(1_500_002), answer("end", {}, child="svc-job-2"),
    ], options)["states"]
    assert [action["id"] for action in rows[4]["actions"]] == ["svc-job-1"]
    assert rows[7]["actions"] == [dict(id="svc-job-1", op="signal", signal="KILL")]
    assert [action["id"] for action in rows[9]["actions"]] == ["svc-job-2"]
    run(root, [event("beat", compute_jobs=[])])
    start = [*begin[:2], answer("fetch", dict(job, restartable=True)), *begin[3:]]
    rows = run(root, [*start, event("in", "svc-job-1", line="🙂" * 5000 + "ok\0"),
                      tick(60_000), tick(1_500_000), event("exit", "svc-job-1", code=-9),
                      tick(1_500_001)])["states"]
    log = rows[7]["actions"][0]["body"]["log"]
    assert len(log.encode()) <= 16_000 and log.endswith("ok")
    assert rows[8]["actions"][0]["signal"] == "KILL" and not rows[-1]["actions"]
    assert (root / "jobs" / jid / "work").is_dir()
    rows = run(root, [*start[:4], answer("end", {}), tick()])["states"]
    assert rows[3]["actions"][0]["body"]["failure_kind"] == "runner_restart"
    assert (root / "jobs" / jid / "work").is_dir()
    run(root, [event("beat", compute_jobs=[])])
    print("Services simulated compute probes, residue gate, bounded log and silence cutoff passed")


def side(root):
    rows = run(root, [
        event("beat", relay_hints_v1=True), tick(),
        answer("sources", {"importers": [dict(source="zoom"), dict(source="not-a-source")]},
               child="svc-importers"),
        tick(), event("exit", "svc-side-2", code=1), tick(), tick(9_999), tick(10_000),
        tick(60_000), event("beat", importers_hint=True), tick(60_001),
        answer("sources", {}, status=403, child="svc-importers"), tick(60_002), tick(90_002),
    ], settings=dict(config, side_jobs=True, close_assigned=True))["states"]
    assert rows[1]["actions"][1]["args"] == ["close-calls"]
    assert rows[3]["actions"][0]["args"] == ["importers"]
    assert [a["path"] for a in rows[5]["actions"]] == ["imports/sources/zoom/status"]
    assert not rows[6]["actions"] and rows[7]["resident"] == 2
    assert not rows[8]["actions"] and rows[10]["actions"][0]["path"] == "runners/importers"
    assert rows[12]["actions"][0]["signal"] == "TERM" and rows[13]["actions"][0]["signal"] == "KILL"
    print("Services side job crash, backoff, hints and stop escalation passed")


def inbox(root):
    options = dict(config, synthetic_inbox=True)
    key = "svc-inbox-1"

    def reply(action, body, status=200):
        return answer("inbox-" + action, body, status, "svc-inbox")

    opening = [tick(), reply("poll", {"inbox_rewrites": True}), tick()]
    running = opening + [reply("claim", {"job": rewrite}), tick()]
    valid = dict(type="result", subtype="success", result="ok")
    rows = run(root, running + [
        event("in", key, line=json.dumps(valid)), event("exit", key, code=0), tick(),
        reply("complete", {}), tick(), reply("claim", {}), tick(),
    ], options)["states"]
    assert rows[0]["actions"][0]["body"] == {"live": []}
    assert [a["op"] for a in rows[4]["actions"]] == ["spawn", "out", "close"]
    assert rows[4]["actions"][0]["args"] == []
    assert rows[4]["actions"][1]["frame"]["source"] == rewrite["source"]
    assert rows[7]["actions"][0]["body"] == {"id": "fixture", "result": "ok"}
    assert rows[9]["actions"][0]["tag"] == "inbox-claim"
    assert not rows[-1]["busy"] and not any((root / ".rattle-rewrites").iterdir())
    assert rows[4]["actions"][1]["frame"]["effort"] == "low"
    for model in ("claude-demo", "claude-sonnet-5-6"):
        variant = opening + [reply("claim", dict(job=dict(rewrite, model=model))), tick()]
        row = run(root, variant + [event("exit", key, code=0)], options)["states"][4]
        assert row["actions"][1]["frame"].get("effort") == ("low" if model.endswith("5-6") else None)
    for bad in [dict(rewrite, source="bad"), dict(rewrite, model="gpt-demo"),
                dict(rewrite, subscription=dict(rewrite["subscription"], synthetic=False)),
                dict(rewrite, subscription=dict(rewrite["subscription"], billing="api"))]:
        rows = run(root, opening + [reply("claim", dict(job=bad)), tick()], options)["states"]
        assert rows[-1]["actions"][0]["body"]["result"] is None
    for invalid in [dict(valid, permission=True), dict(valid, type="tool"), dict(valid, result="x" * 4097)]:
        rows = run(root, running + [
            event("in", key, line=json.dumps(invalid)), tick(), event("exit", key, code=0), tick(),
        ], options)["states"]
        assert rows[-3]["actions"][0]["signal"] == "KILL"
        assert rows[-1]["actions"][0]["body"]["result"] is None
    rows = run(root, running + [tick(25_000), event("exit", key, code=-9), tick()], options)["states"]
    assert rows[-3]["actions"][0]["signal"] == "KILL" and rows[-1]["actions"][0]["body"]["result"] is None
    bounded = list(opening)
    for _ in range(24):
        bounded.extend([reply("claim", {"job": dict(rewrite, source="")}), tick(), reply("complete", {}), tick()])
    assert not run(root, bounded, options)["states"][-1]["busy"]
    waiting = opening + [tick(60_000), reply("poll", {"inbox_rewrites": True}), tick(),
                         reply("claim", {}, 503), tick(), reply("claim", {}), tick()]
    rows = run(root, waiting, options)["states"]
    assert not rows[-5]["actions"] and rows[-3]["actions"][0]["tag"] == "inbox-claim" and not rows[-1]["busy"]
    print("Services serial inbox drain, limits, timeout, queued wake and refusal passed")


def loopback(root, repo):
    # Run the actual event loop, sidecar, HTTP client and two fake children.
    source = root / "source"
    source.mkdir()

    def git(*args):
        return subprocess.run(["git", *args], cwd=source, text=True, capture_output=True,
                              check=True, timeout=10).stdout.strip()

    git("init", "-q")
    (source / "source.txt").write_text("selected revision")
    (source / "AGENTS.md").write_text("fetched rules")
    git("add", "source.txt", "AGENTS.md")
    git("-c", "user.email=fixture@example.test", "-c", "user.name=Fixture", "commit", "-qm", "first")
    revision = git("rev-parse", "HEAD")
    (source / "source.txt").write_text("newer revision")
    git("-c", "user.email=fixture@example.test", "-c", "user.name=Fixture", "commit", "-qam", "next")
    newest = git("rev-parse", "HEAD")
    with_input = dict(job, repo="example/source", ref=revision, files_base64=archive())
    watched = threading.Event()
    finished = threading.Event()
    rewritten = threading.Event()
    claims = []
    heartbeats = []
    keys = []
    frames = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status=200, value=None):
            payload = json.dumps({} if value is None else value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if self.path.endswith("/runners/assignments"):
                self.reply(value=[assignment, dict(assignment, bot="new"), dict(assignment, bot="error"),
                                  dict(assignment, bot="old", state="archived")])
            elif self.path.endswith("/compute/" + jid):
                self.reply(value=with_input)
            else:
                self.reply(404)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/runners/heartbeat"):
                heartbeats.append(data)
                self.reply(value={"compute_jobs": [listed]})
            elif self.path.endswith("/runner-claude-logins"):
                self.reply(value={"inbox_rewrites": data == {"live": []}})
            elif self.path.endswith("/runner-inbox-rewrites/claim"):
                self.reply(value={"job": None if claims else rewrite})
                claims.append(data)
            elif self.path.endswith("/runner-inbox-rewrites/complete"):
                frames.append(data)
                self.reply()
                rewritten.set()
            elif self.path.endswith("/runners/watchers"):
                frames.append(data)
                self.reply(503)
                watched.set()
            elif self.path.endswith("/compute/" + jid):
                frames.append(data)
                if data.get("starting") or data.get("state") == "done":
                    keys.append(self.headers.get("Idempotency-Key"))
                self.reply(value={"stop": False})
                if data.get("state") == "done":
                    finished.set()
            elif self.path.endswith("/jobs/claim"):
                self.reply(value={"attempt": None})
            else:
                self.reply(404)

    (root / "fake").mkdir()
    (root / "fake" / "rewrite.py").write_text("""
import os, sys, json
from pathlib import Path
assert Path(os.environ['HOME']) == Path.cwd().parent / 'home'
assert not list(Path.cwd().iterdir()) and not list(Path.home().iterdir())
assert not sys.argv[1:]
frame = json.load(sys.stdin)
assert frame['tools'] == [] and 'subscription' not in frame
assert json.loads(frame['source']) == {'message': 'demo'}
print(json.dumps(dict(type='result', subtype='success', result='rewritten')))
""")
    (root / "fake" / "job.py").write_text("""
import os, sys
from pathlib import Path
assert sys.argv[1:] == ['test-only']
assert Path('source.txt').read_text() == 'selected revision'
assert Path('payload.txt').read_text() == 'fixture'
assert Path(os.environ['HOME']) == Path.cwd()
assert 'remote "origin"' not in Path('.git/config').read_text()
assert not Path('.git/FETCH_HEAD').exists()
(Path(os.environ['OUT']) / 'result.txt').write_text('archive output')
print('job-log')
""")
    (root / "fake" / "watcher.py").write_text(
        "from pathlib import Path\nimport os\nassert os.environ['HUB_BOT'] == 'demo'\n"
        "assert os.environ['TICO_WATCHER'] == 'queue'\n"
        "(Path(os.environ['TICO_WATCHER_STATE']) / 'cursor').write_text('after')\nprint('watch-log')")
    cursor = repo / ".state" / "queue" / "cursor"
    cursor.write_text("before")
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        sources = dict(new="source", demo="source", error="missing", old="source")
        (root / "runner.json").write_text(json.dumps(dict(
            config, job_repos={"example/source": "source"}, synthetic_inbox=True,
            bot_sources=sources, url=f"http://127.0.0.1:{server.server_port}")))
        child = subprocess.Popen([sys.executable, str(supervisor), "--root", root,
                                  "--binary", binary, "run"], stdout=subprocess.DEVNULL)
        try:
            assert watched.wait(12) and finished.wait(12) and rewritten.wait(12)
            assert {"id": "fixture", "result": "rewritten"} in frames
            assert not any((root / ".rattle-rewrites").iterdir())
            fetched = root / "bots" / "bot-new"
            assert (fetched / "source.txt").read_text() == "newer revision"
            assert 'remote "origin"' not in (fetched / ".git" / "config").read_text()
            assert not any((root / ".rattle-fetch").iterdir())
            assert not (root / "bots" / "bot-old").exists()
            readiness = heartbeats[0]["readiness"]["bots"]
            assert readiness["new"]["ready"] and readiness["new"]["repository_revision"] == newest
            assert not readiness["error"]["ready"] and "fetch" in readiness["error"]["problems"][0]
            assert not readiness.get("old")
            assert heartbeats[0]["agent_instructions"]["new"] == "fetched rules"
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and (not cursor.exists() or cursor.read_text() != "before"):
                time.sleep(0.05)
            assert cursor.read_text() == "before"
            assert any(f.get("log") == "job-log" and f.get("state") == "done" for f in frames)
            assert any(f.get("output") == "watch-log" for f in frames)
            receipt = next(f for f in frames if f.get("state") == "done")
            expected = hashlib.sha256(f"start {jid} {stamp}".encode()).hexdigest()[:32]
            assert keys[0] == str(uuid.UUID(expected))
            assert keys[1] != keys[0] and str(uuid.UUID(keys[1])) == keys[1]
            assert uuid.UUID(keys[1]).version == 4
            output = io.BytesIO(base64.b64decode(receipt["output_base64"], validate=True))
            with tarfile.open(fileobj=output, mode="r:gz") as result:
                assert result.extractfile("result.txt").read() == b"archive output"
        finally:
            child.terminate()
            child.wait(timeout=10)
            server.shutdown()
            server_thread.join(timeout=5)
        assert child.returncode == 0
    print("Services loopback, local checkout, rewrite, fake job and watcher rollback passed")


with tempfile.TemporaryDirectory(prefix="runner-rattle-services-", dir="/tmp") as directory:
    root = Path(directory)
    repository = fixture(root)
    readiness(root)
    versions(root)
    harness_schedule(root)
    harness_labels(root)
    mcp_probes(root)
    summary(root)
    extra_checks(root)
    declarations(root, repository)
    proxy_routes(root, repository)
    watchers(root)
    archives(root)
    jobs(root)
    pressure(root)
    probes(root)
    side(root)
    inbox(root)
    loopback(root, repository)
