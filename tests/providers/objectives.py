"""Native objectives, waiting goals and the command menu on synthetic children."""
import hashlib
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

from threads import ROOT, Handler
from wire import validate_completion, validate_events, validate_start

CLAUSE = ("Or, if the only work left is waiting on someone or something else (an answer, a review or merge, "
          "another bot, a deploy, a set time), the goal also holds for now when the last message says "
          "\"Waiting on: <what>\". Don't poll for it: a reply, a task answer, a watcher or a routine wakes the bot.")
SHORT = "Ship it"
LONG = "x" * 3990
# runtime, objective, answer, judge's reason, reported status, reported note
GOALS = {
    "quoted": ("claude", SHORT, "Done.", 'The bot said \\"Waiting on: the deploy\\" so it holds',
               "paused", "Waiting on: the deploy"),
    "answer": ("claude", SHORT, "Done.\n\nWaiting on: **Ana's review**", "It holds for now",
               "paused", "Waiting on: Ana's review"),
    "met": ("claude", SHORT, "Shipped.", "All work landed", "met", "All work landed"),
    "native": ("codex", SHORT, "Say \"Waiting on: <what>\".\nWaiting on: CI", "", "paused", "Waiting on: CI"),
    "long": ("codex", LONG, "Shipped.", "", "met", ""),
}
# Two bots stage the same company skills. One then has them uninstalled.
MANAGED = {"kept": "kept", "dropped": "dropped", "removed": "dropped"}
CASES = (*GOALS, *MANAGED)
SKILLS = {name: [dict(path="SKILL.md", content=f"---\nname: {name}\ndescription: Company {name}\n---\n")]
          for name in ("audit", "deploy")}
BUNDLES = {hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest(): name
           for name, files in SKILLS.items()}
COMPACT = dict(name="compact", args="[instructions]", help="Compact this conversation", kind="harness")

FIXTURE = r'''
import json, os, sys
from pathlib import Path

case = os.environ["TICO_FIXTURE_CASE"]
row = json.loads((Path(__file__).parent / "cases.json").read_text()).get(case)

def emit(**data):
    print(json.dumps(data), flush=True)

def read():
    return json.loads(sys.stdin.readline())

def rpc(method):
    req = read()
    assert req["method"] == method, req
    return req

if row is None:
    assert ("--add-dir" in sys.argv) == (case != "removed")
    read()
    emit(type="system", subtype="init", session_id="thread-" + case)
    emit(type="result", result="done")
elif Path(__file__).stem == "claude":
    assert read()["message"]["content"][0]["text"] == "/goal " + row["native"]
    emit(type="system", subtype="init", session_id="thread-" + case)
    emit(type="attachment", attachment=dict(type="goal_status", sentinel=False, met=False, condition=row["native"]))
    emit(type="assistant", message=dict(id="reply", content=[dict(type="text", text=row["answer"])]))
    emit(type="attachment", attachment=dict(type="goal_status", met=True, condition=row["native"],
                                            reason=row["reason"]))
    emit(type="result", result=row["answer"])
else:
    emit(id=rpc("initialize")["id"], result={})
    rpc("initialized")
    emit(id=rpc("thread/start")["id"], result=dict(thread=dict(id="demo")))
    goal = rpc("thread/goal/set")
    assert goal["params"]["objective"] == row["native"]
    emit(id=goal["id"], result=dict(goal=dict(status="active")))
    emit(id=rpc("turn/start")["id"], result=dict(turn=dict(id="work")))
    emit(method="turn/started", params=dict(threadId="demo", turn=dict(id="work")))
    emit(method="item/completed", params=dict(threadId="demo", turnId="work", item=dict(
         type="agentMessage", id="reply", text=row["answer"], phase="final_answer")))
    emit(method="thread/goal/updated", params=dict(threadId="demo", goal=dict(
         status="complete", objective=row["native"])))
    emit(method="turn/completed", params=dict(threadId="demo", turn=dict(id="work", status="completed")))
sys.stdin.read()
'''


def native(objective):
    full = objective + " " + CLAUSE
    return full if len(full) <= 4000 else objective


def goal(case):
    return dict(id="goal-" + case, status="active", updated_at="one", objective=GOALS[case][1])


class ObjectiveHub(Handler):
    def do_GET(self):
        path = self.path.removeprefix("/api/v2/")
        aid = path.split("/")[1] if path.startswith("attempts/") else ""
        if path.endswith("/goal") and aid in GOALS:
            self.reply(dict(goal=goal(aid)))
        elif path.endswith("/skills") and aid in MANAGED:
            skills = [] if aid == "removed" else [dict(name=n, sha256=sha) for sha, n in BUNDLES.items()]
            self.reply(dict(skills=skills))
        elif path.startswith("skills/bundles/"):
            self.reply(dict(files=SKILLS[BUNDLES[path.rsplit("/", 1)[1]]]))
        else:
            self.reply([])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        hub = self.server
        aid, action = self.path.split("/")[-2:]
        if action == "claim":
            if hub.index == len(CASES) or len(hub.done) != hub.index:
                self.reply({})
                return
            case = CASES[hub.index]
            hub.index += 1
            attempt = dict(id=case, bot=MANAGED.get(case, "agent-" + case), config=dict(runtime="claude"),
                           fixture_environment=dict(TICO_FIXTURE_CASE=case), lease_seconds=90, prompt=case)
            if case in MANAGED:
                attempt["company_skills"] = True
            else:
                held = goal(case)
                attempt.update(chat_goal=held, config=dict(runtime=GOALS[case][0]))
                if GOALS[case][0] == "codex":
                    attempt["task"] = dict(goal=dict(goal_id=held["id"]))
                else:
                    attempt["message"] = dict(body="/goal " + held["objective"], refs=dict(
                        goal_action="set", goal_id=held["id"], goal_revision=held["updated_at"],
                        goal_objective=held["objective"]))
            self.reply(dict(attempt=attempt))
        elif action == "events":
            validate_events(data)
            hub.events.setdefault(aid, {}).update({e["seq"]: e for e in data["events"]})
            self.reply(dict(ack_seq=data["events"][-1]["seq"]))
        elif action == "heartbeat":
            self.reply(dict(turns_at_once=1))
        elif action == "started":
            validate_start(data)
            self.reply({})
        elif action == "complete":
            hub.done[aid] = data
            self.reply({})
            if len(hub.done) == len(CASES):
                hub.end.set()
        else:
            self.reply({})


def turns(root, binary, hub):
    fake = root / "fake"
    fake.mkdir()
    for name in ("claude", "codex"):
        (fake / (name + ".py")).write_text(FIXTURE)
    (fake / "cases.json").write_text(json.dumps({
        case: dict(native=native(row[1]), answer=row[2], reason=row[3]) for case, row in GOALS.items()}))
    config = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="objectives", projects_dir="projects",
                  token="synthetic", keep_warm=False, capacity=1)
    (root / "runner.json").write_text(json.dumps(config))
    child = subprocess.Popen([sys.executable, ROOT / "supervisor.py", "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert hub.end.wait(60), f"objective cases stopped at {hub.index}"
        child.terminate()
        assert child.wait(timeout=10) == 0, "objective shutdown"
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    for case in CASES:
        row = hub.done[case]
        validate_completion(row)
        assert row["outcome"] == "completed", "outcome " + case
        if case in GOALS:
            _, objective, answer, _, status, note = GOALS[case]
            assert row["text"] == answer, "answer " + case
            events = [e["payload"] for _, e in sorted(hub.events[case].items()) if e["kind"] == "goal"]
            assert events, "goal events " + case
            for event in events:
                assert event["objective"] == objective, "objective " + case
                assert event["goal_id"] == "goal-" + case and event["revision"] == "one"
            assert (events[-1]["status"], events[-1]["note"]) == (status, note), "goal result " + case
        print("PASS objective turn", case)


def menus(root, binary):
    bots = dict(kept="claude", dropped="claude", other="codex", empty="claude")
    for bot in bots:
        repo = root / "projects" / ("bot-" + bot)
        repo.mkdir(parents=True)
        (repo / "AGENTS.md").write_text("synthetic")
        if bot == "empty":
            continue
        claude = repo / ".claude"
        for folder in ("skills/deploy", "skills/hidden", "skills/unnamed", "skills/linked", "commands/ops"):
            (claude / folder).mkdir(parents=True)
        (claude / "skills/deploy/SKILL.md").write_text(
            "---\nname: deploy\ndescription: >\n  Ship the\n  site\nargument-hint: [env]\n---\n")
        (claude / "skills/hidden/SKILL.md").write_text("---\nuser-invocable: false\n---\n")
        (claude / "skills/unnamed/SKILL.md").write_text("---\ndescription: " + "é" * 90 + "\n---\n")
        (repo / "outside.md").write_text("---\nname: linked\n---\n")
        (claude / "skills/linked/SKILL.md").symlink_to(repo / "outside.md")
        (claude / "commands/compact.md").write_text("x")
        (claude / "commands/bad name.md").write_text("x")
        (claude / "commands/ops/Restart.md").write_text("---\ndescription: Restart it\n---\n")

    def report(builtins):
        probe = dict(installed=True, authenticated="ready", commands=builtins)
        config = dict(runner_id="objectives", projects_dir="projects", runtimes=dict(claude=probe, codex=probe))
        rows = [dict(state="active", runner_id="objectives", bot=bot, config=dict(runtime=runtime, model="fixture"))
                for bot, runtime in bots.items()]
        process = subprocess.run([binary, "--services"], cwd=root, env=dict(TICO_SYNTHETIC="1", HOME=str(root)),
                                 input=json.dumps(dict(events=[], config=config, assignments=rows)) + "\n",
                                 text=True, capture_output=True, timeout=20, check=True)
        found = json.loads(process.stdout)["readiness"]["bots"]
        return {bot: found[bot]["commands"] for bot in bots}

    offered = report([COMPACT])
    assert offered["other"] == [COMPACT], "only Claude reads repository commands"
    assert offered["empty"] == [COMPACT], "a checkout without commands"
    repository = [COMPACT,
                  dict(name="deploy", args="[env]", help="Ship the site", kind="harness"),
                  dict(name="unnamed", args="", help="é" * 79 + "…", kind="harness"),
                  dict(name="restart", args="", help="Restart it", kind="harness")]
    assert offered["dropped"] == repository, "repository commands follow the builtins once"
    assert offered["kept"] == repository + [
        dict(name="audit", args="", help="Company audit", kind="harness")], "company skills come last"
    many = [dict(COMPACT, name=f"c{i}") for i in range(29)]
    assert report(many)["kept"] == many + [repository[1]], "command cap"
    assert not any(report([]).values()), "a harness without commands offers none"
    print("PASS command menus")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp, \
            HTTPServer(("127.0.0.1", 0), ObjectiveHub) as hub:
        hub.done, hub.events, hub.index, hub.end = {}, {}, 0, Event()
        Thread(target=hub.serve_forever, daemon=True).start()
        try:
            path = Path(sys.argv[1]).resolve()
            turns(Path(tmp), path, hub)
            menus(Path(tmp), path)
        finally:
            hub.shutdown()
