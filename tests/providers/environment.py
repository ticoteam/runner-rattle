"""Claim fields that shape a turn's environment. Synthetic labels, fake Pi and a loopback hub only."""
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from threads import ROOT, Handler
from wire import validate_completion, validate_start

HUB, REPO, SETTING = "TICO_FIXTURE_HUB_MCP", "TICO_FIXTURE_GH_REPO", "TICO_FIXTURE_SETTING_"
HOST = "eu.acme.example"


def grant(id, env, value, kind="setting"):
    return dict(id=id, name=env, env=env, kind=kind, value=value)


# Claim fields, then the labels the fake provider must see. The kept turns share a session.
CASES = {
    "omitted": ({}, {}),
    "enabled": (dict(hub_mcp=True), {}),
    "null": (dict(hub_mcp=None), {}),
    "off": (dict(hub_mcp=False), {HUB: "off"}),
    "setting": (dict(synthetic_lease=True, fixture_grants=[
        grant("s1", "ACME_HOST", HOST), grant("s2", "ACME_PORT", 8443)]),
        {SETTING + "ACME_HOST": HOST, SETTING + "ACME_PORT": "8443"}),
    "refused": (dict(fixture_grants=[
        grant("s1", "ACME_LABEL", "other-kind", "env"), grant("s2", "ACME_API_KEY", "mislabeled"),
        grant("s3", "TICO_PROFILE", "elsewhere"), grant("s4", "PATH", "elsewhere"),
        grant("s5", "ACME_LINK", "https://acme.example"), grant("s6", "ACME_FILE", "/elsewhere/file"),
        grant("s7", "ACME_ZONE", "one"), grant("s8", "ACME_ZONE", "two"), grant("s9", "lower", "name")]), {}),
    "repository": (dict(github_repository="Acme/web"), {REPO: "Acme/web"}),
    "address": (dict(github_repository="https://github.com/Acme/web.git"), {REPO: "Acme/web"}),
    "invalid": (dict(github_repository="web; echo /"), {}),
    "kept": (dict(github_repository="Acme/web"), {REPO: "Acme/web"}),
    "same": (dict(github_repository="Acme/web"), {REPO: "Acme/web"}),
    "moved": (dict(github_repository="Acme/api"), {REPO: "Acme/api"}),
    "hubless": (dict(github_repository="Acme/api", hub_mcp=False), {REPO: "Acme/api", HUB: "off"}),
    "region": (dict(github_repository="Acme/api", hub_mcp=False,
                    fixture_grants=[grant("s1", "ACME_HOST", HOST)]),
               {REPO: "Acme/api", HUB: "off", SETTING + "ACME_HOST": HOST}),
}
KEPT = ("kept", "same", "moved", "hubless", "region")
SPOOF = {HUB: "spoof", REPO: "spoof", SETTING + "SPOOF": "spoof", "HUB_MCP": "off", "GH_REPO": "spoof"}

FAKE = r'''
import json, os, sys
from pathlib import Path

folder = Path(__file__).parent
for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "prompt":
        continue
    case = req["message"]
    env = {key: value for key, value in os.environ.items() if key.startswith("TICO_FIXTURE_")}
    assert not {"HUB_MCP", "GH_REPO", "HUB_TOKEN"} & set(os.environ)
    assert not any(k.startswith("ACME_") for k in os.environ)
    (folder / (case + ".json")).write_text(json.dumps(dict(pid=os.getpid(), env=env)))
    reply = case
    if case == "setting":
        lease = Path(os.environ["TICO_LEASE_FILE"]).read_text()
        reply = " ".join([os.environ["TICO_FIXTURE_SETTING_ACME_HOST"], lease])
    for event in [dict(type="session", id=sys.argv[sys.argv.index("--session-id") + 1]),
                  dict(type="message_end", message=dict(role="assistant", content=reply)),
                  dict(type="agent_settled")]:
        print(json.dumps(event), flush=True)
'''


class EnvironmentHub(Handler):
    def do_GET(self):
        self.reply([])

    def do_POST(self):
        row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        if action == "claim":
            if hub.index == len(CASES) or len(hub.done) != hub.index:
                self.reply({})
                return
            case = list(CASES)[hub.index]
            hub.index += 1
            owner = "kept" if case in KEPT else case
            self.reply(dict(attempt=dict(
                id=case, bot="agent-" + owner, thread_id="thread-" + owner, config=dict(runtime="pi"),
                fixture_environment=SPOOF, lease_seconds=90, prompt=case, **CASES[case][0])))
        elif action == "events":
            self.reply(dict(ack_seq=row["events"][-1]["seq"]))
        elif action == "heartbeat":
            self.reply(dict(turns_at_once=1))
        elif action in ("started", "complete"):
            if action == "started":
                hub.started[aid] = row
            else:
                hub.done[aid] = row
            self.reply({})
            if len(hub.done) == len(CASES):
                hub.end.set()
        else:
            self.reply({})


def direct(root, binary):
    """The projection itself, before a provider adds its own labels."""
    for case, (fields, expected) in CASES.items():
        request = dict(op="fixture_environment", directory=str(root),
                       attempt=dict(bot="bot:agent", fixture_environment=SPOOF, **fields))
        proc = subprocess.run([binary, "--turn"], input=json.dumps(request) + "\n", text=True, cwd=root,
                              capture_output=True, timeout=10, env=dict(HOME=str(root)))
        assert proc.returncode == 0, "projection process " + case
        assert json.loads(proc.stdout) == dict(expected, HUB_BOT="agent"), "projection " + case
    print("PASS environment projection")


def run(root, binary, hub):
    fake = root / "fake"
    fake.mkdir()
    (fake / "pi.py").write_text(FAKE)
    cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="environment", projects_dir="projects",
               token="synthetic", keep_warm=True, capacity=1)
    (root / "runner.json").write_text(json.dumps(cfg))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(60), f"environment cases stopped at {hub.index}"
        child.terminate()
        assert child.wait(timeout=10) == 0, "environment shutdown"
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    pids = {}
    for case, (_, expected) in CASES.items():
        validate_start(hub.started[case])
        row = hub.done[case]
        validate_completion(row)
        assert row["outcome"] == "completed", "outcome " + case
        # A setting stays readable beside a lease label that is masked.
        assert row["text"] == (HOST + " ••••" if case == "setting" else case), "reply " + case
        seen = json.loads((fake / (case + ".json")).read_text())
        pids[case], env = seen["pid"], seen["env"]
        labels = {k: v for k, v in env.items() if k in (HUB, REPO) or k.startswith(SETTING)}
        assert labels == expected, "child labels " + case
        print("PASS environment", case)
    assert pids["same"] == pids["kept"], "an unchanged environment keeps its process"
    changed = [pids[case] for case in KEPT[1:]]
    assert len(set(changed)) == len(changed), "a changed environment needs a new process"
    print("PASS environment reuse")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), EnvironmentHub) as hub:
        hub.index, hub.started, hub.done, hub.end = 0, {}, {}, Event()
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            root, binary = Path(tmp), Path(sys.argv[1]).resolve()
            direct(root, binary)
            run(root, binary, hub)
        finally:
            hub.shutdown()
