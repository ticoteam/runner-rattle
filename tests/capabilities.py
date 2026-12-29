"""Observe real heartbeat order separately from the behavior behind each offer."""
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
import json
import re
import subprocess
import sys
import tempfile

from negotiation import Endpoint

assert __debug__
binary = Path(sys.argv[1]).resolve()
pin = Path(sys.argv[2]) / "runner-rs/src"
contracts = pin.parents[1] / "contracts/runner"
source = (pin / "lanes.rs").read_text()


def value(token):
    if token.startswith('"'):
        return json.loads(token)
    file, key = source, token
    if token.startswith("crate::"):
        _, mod, key = token.split("::")
        path = pin / (mod + ".rs")
        file = (path if path.exists() else pin / mod / "mod.rs").read_text()
    return re.search(r'const ' + key + r': &str = "([^"]+)"', file)[1]


def names(key):
    array = source.split("const " + key + ":", 1)[1].split("= &[", 1)[1].split("];", 1)[0]
    return [value(v.strip()) for v in re.sub(r"//[^\n]*", "", array).split(",") if v.strip()]


wire = names("CAPABILITIES") + [value(t) for t in (
    "crate::screen::CAPABILITY", "crate::browser::CAPABILITY", "PLAN_USAGE",
    "COMPUTER_LOGINS", "crate::job_probes::PLAIN", "BURST_LEASE")]
newest = [value("BURST_LEASE")] + names("NEWEST_FIRST")
assert len(wire) == len(set(wire)) == len(newest) == 41 and set(wire) == set(newest)
our_source = (Path(__file__).resolve().parents[1] / "src/engine/negotiation.rt").read_text()
for key, expected in [("WIRE", wire), ("ORDER", newest)]:
    block = our_source.split("const " + key + ":", 1)[1].split("];", 1)[0]
    assert re.findall(r'"([^"]+)"', block) == expected, key

base = set("""task_lanes_v2 session_roots_v1 task_goals_v1 capacity_continue_v1 source_continue_v1
turns_at_once_v1 private_lanes_v1 threads_v1 harness_allocation_v1 make_page fork_session_v1 fresh_session_v1
voice_sessions_v1 voice_session_resume_v1 antigravity_acp_v1""".split())
optional = set("""model_sign_out_v1 model_remove_v1 model_connect_v1 claude_login_v1 inbox_rewrites_v1
inbox_rewrites_v2 push_hints_v1 voice_inputs_v1 relay_hints_v1 burst_preparation_v1 compute_jobs_v1
browser_v1 plan_usage_v1 computer_logins_v1 compute_jobs_v2 burst_lease_v1""".split())
managed = {"model_subscriptions_v1", "model_subscription_activation_v1", "plan_switch_resume_v1",
           "antigravity_plan_v1", "attempt_credentials_v1"}
enabled = base | optional | managed
granted = dict(computer_logins_v1=True, readiness_compute_jobs=True)
settings = dict(synthetic_accounts=True, synthetic_plans=True, features=granted,
                synthetic_acp_plans=True, synthetic_attempt_plans=True,
                synthetic_events=True, sync_bots=True, synthetic_inbox=True, burst_managed=True,
                synthetic_burst_checkouts=dict(demo=dict(source="demo", repository="demo/name")),
                synthetic_browser=True, synthetic_integrations=dict(pages=[]), fake_docker=True,
                job_probe=dict(objects=[], work_bytes=65536, docker_bytes=1048576, in_slice=True))
forced = [*wire, "unknown_v1"]


class Hub(Endpoint):
    def do_GET(self):
        self.answer(200, self.server.rows if self.path.endswith("/assignments") else {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        h = self.server
        if not self.path.endswith("/heartbeat"):
            return self.answer(200, {})
        caps = body["capabilities"]
        if not h.finished.is_set():
            h.beats.append(caps)
            h.bodies.append(body)
            h.profiles.append(body["readiness"].get("computer_profile"))
            rejected = [i for i, name in enumerate(caps) if name not in h.allowed]
            if len(caps) > h.limit or rejected:
                detail = "body.capabilities: invalid list"
                if h.indexed and len(caps) <= h.limit:
                    detail = "; ".join(f"body.capabilities.{i}: unknown" for i in rejected)
                return self.answer(422, dict(error=dict(detail=detail)))
            if h.reject_browser and "browser" in body["readiness"]:
                detail = ("body.readiness.StructuredReadiness.browser: Extra inputs are not permitted; "
                          "body.readiness.dict[constrained-str,bool].schema_version: Input should be a valid boolean")
                return self.answer(422, dict(error=dict(code="validation", detail=detail)))
            h.finished.set()
        self.answer(200, dict(features=granted))


def observe(label, cfg, offered, allowed, limit=100, indexed=False, rows=(), reject_browser=False):
    with tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as h:
            h.beats, h.finished = [], Event()
            h.rows, h.profiles = rows, []
            h.bodies, h.reject_browser = [], reject_browser
            h.allowed, h.limit, h.indexed = allowed, limit, indexed
            Thread(target=h.serve_forever, daemon=True).start()
            config = dict(cfg, url=f"http://127.0.0.1:{h.server_port}", runner_id="offers",
                          token="synthetic", projects_dir="projects")
            (Path(tmp) / "runner.json").write_text(json.dumps(config))
            proc = subprocess.Popen([sys.executable, Path(__file__).resolve().parents[1] / "supervisor.py",
                                     "--root", tmp, "--binary", binary, "run"], stdout=subprocess.DEVNULL)
            try:
                assert h.finished.wait(12), (label, h.beats[-1:], proc.poll())
                expect = [name for name in wire if name in offered]
                if label in ("default", "compute-ungranted"):
                    assert all("compute" not in b["readiness"] and "compute_running" not in b for b in h.bodies)
                if "compute_jobs_v2" in offered:
                    assert h.bodies[0]["readiness"]["compute"]["plain"] is True
                    assert "compute_running" in h.bodies[0]
                for i, row in enumerate(h.beats):
                    assert row == expect, (label, i, row, expect)
                    assert h.profiles[i] == (cfg.get("default_profile", "") if "computer_logins_v1" in offered else None)
                    if i == len(h.beats) - 1:
                        break
                    if indexed and len(row) <= limit:
                        expect = [name for name in row if name in allowed]
                    else:
                        expect.remove(next(name for name in newest if name in row))
                assert len(h.beats) <= 20
                if reject_browser:
                    first, second, last = h.bodies
                    assert "browser" in first["readiness"] and "plan_usage_v1" in first["capabilities"]
                    assert second == dict(first, capabilities=[c for c in first["capabilities"] if c != "plan_usage_v1"])
                    assert last == dict(second, readiness={k: v for k, v in second["readiness"].items() if k != "browser"})
                if label.startswith("selective-"):
                    assert len(h.beats) == 2
                    assert h.bodies[1] == dict(h.bodies[0], capabilities=expect)
                # The pin tries the burst suffix before NEWEST_FIRST even
                # against a server that accepts burst but rejects newer jobs.
                lost = allowed.intersection(offered) - set(expect)
                assert lost == ({"burst_lease_v1"} if label == "0.6.458-bare" else set()), (label, lost)
                print("offers", label, "posts", len(h.beats), "accepted", " ".join(expect),
                      "known dropped", sorted(lost), flush=True)
            finally:
                proc.terminate()
                proc.wait(timeout=10)
                h.shutdown()
            assert proc.returncode == 0


observe("default", {}, base, set(wire))
observe("plans-without-accounts", dict(synthetic_plans=True, synthetic_acp_plans=True, synthetic_attempt_plans=True),
        base, set(wire))
observe("accounts-without-plans", dict(settings, synthetic_plans=False), enabled - managed, set(wire))
observe("without-acp-plans", dict(settings, synthetic_acp_plans=False), enabled - {"antigravity_plan_v1"}, set(wire))
observe("without-attempt-plans", dict(settings, synthetic_attempt_plans=False),
        enabled - {"attempt_credentials_v1"}, set(wire))
observe("compute-ungranted", dict(settings, features=dict(computer_logins_v1=True)),
        enabled - {"compute_jobs_v2"}, set(wire))
for cap in sorted(managed):
    observe("selective-" + cap, settings, enabled, enabled - {cap}, indexed=True)
legacy = dict(bot="demo", state="active", config=dict(runtime="codex"))
shared = dict(legacy, computer_logins_v1=True)
archived = dict(legacy, bot="old", state="archived")
observe("mixed-logins", settings, enabled - {"computer_logins_v1"}, set(wire),
        rows=[shared, dict(legacy, bot="older")])
observe("latest-active-logins", settings, enabled, set(wire), rows=[legacy, shared, archived])
observe("override-denied", dict(fixture_capabilities=forced, job_probe=dict(work_bytes=0),
                               synthetic_browser=True), base, set(wire))
observe("list-only", settings, enabled, enabled - {"burst_lease_v1", "compute_jobs_v2"})
observe("plan-and-browser", settings, enabled, enabled - {"plan_usage_v1"}, indexed=True, reject_browser=True)
for cap in ["make_page", "fork_session_v1", "fresh_session_v1", "voice_session_resume_v1"]:
    observe("selective-" + cap, {}, base, base - {cap}, indexed=True)
retired = set(json.loads((contracts / "wire.json").read_text()).get("retired", {}).get(
    "heartbeat.request.capabilities[]", {}).get("values", []))
releases = sorted((contracts / "releases").glob("*/requests.json"))
assert releases
for path in [contracts / "requests.json", *releases]:
    schema = json.loads(path.read_text())["$defs"]["Heartbeat"]["properties"]["capabilities"]
    allowed = set(schema["items"]["enum"])
    if path in releases:
        allowed -= retired
    else:
        assert not set(wire) - allowed
    for indexed in [False, True]:
        observe(path.parent.name + ("-indexed" if indexed else "-bare"),
                settings, enabled, allowed, schema["maxItems"], indexed)
