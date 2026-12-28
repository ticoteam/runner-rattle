"""Observe full and shortened prompts without recording the prompt text."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint


CLAUDE = r'''
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
folder = pathlib.Path.cwd().name
text = json.loads(sys.stdin.readline())["message"]["content"][0]["text"]
session = "synthetic-" + folder
resumed = sys.argv[sys.argv.index("--resume") + 1] if "--resume" in sys.argv else ""
summary = dict(folder=folder, short="standing context of this conversation is unchanged" in text,
               full="synthetic-strategy-marker" in text, opening="an AI teammate at" in text,
               resumed=resumed, leaked="fixture-opaque-guidance" in text)
with (root/"seen").open("a") as f:
    f.write(json.dumps(summary) + "\n")
print(json.dumps(dict(type="system", subtype="init", session_id=session)), flush=True)
print(json.dumps(dict(type="result", result="ok", usage=dict(input_tokens=1000, output_tokens=1))), flush=True)
sys.stdin.read()
'''


class Guidance(Endpoint):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        hub = self.server
        if self.path.endswith("/runners/heartbeat"):
            return self.answer(dict(turns_at_once=1, run_session=True))
        if self.path.endswith("/jobs/claim"):
            i = hub.index
            if i == len(hub.jobs) or i != len(hub.done):
                return self.answer({})
            bot, n = hub.jobs[i]
            hub.index += 1
            leaf = hub.projects / bot / "AGENT.md"
            if bot == "linked":
                if n == 2:
                    (leaf.parent / "rules.md").write_text("fixture-opaque-guidance updated")
                if n in (3, 4):
                    leaf.unlink()
                    leaf.symlink_to("../outside" if n == 3 else "missing")
            else:
                if n == 2:
                    leaf.unlink()
                if n in (4, 6):
                    leaf.write_text("fixture-opaque-guidance" + (" changed" if n == 6 else ""))
            aid = bot + str(n)
            return self.answer(dict(attempt=dict(id=aid, bot=bot, config=dict(runtime="claude"),
                run_session=True, lease_seconds=90, fixture_guidance="constant-claim",
                learned=dict(strategy="synthetic-strategy-marker"),
                conversation=dict(id=bot, kind="task"), task=dict(id="job", title="fixture"),
                message=dict(id="m-" + aid, from_actor="human:fixture", body="question"))))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = body
            if len(hub.done) == len(hub.jobs):
                hub.finished.set()
        self.answer({})


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Guidance) as hub):
        root = Path(tmp)
        hub.projects = root / "projects"
        for bot in ("linked", "regular"):
            path = hub.projects / bot
            path.mkdir(parents=True)
            if bot == "linked":
                (path / "rules.md").write_text("fixture-opaque-guidance")
                (path / "AGENT.md").symlink_to("rules.md")
            else:
                (path / "AGENT.md").write_text("fixture-opaque-guidance")
            git(root, bot, "init", "-q", "-b", "main")
            git(root, bot, "add", "--", ".")
            git(root, bot, "commit", "-qm", "synthetic rules")
        (hub.projects / "outside").write_text("fixture-opaque-guidance outside")
        (root / "fake").mkdir()
        (root / "fake/claude.py").write_text(CLAUDE)
        cfg = dict(url=f"http://127.0.0.1:{hub.server_port}", runner_id="rules", token="synthetic",
                   projects_dir="projects", repos=dict(linked="projects/linked", regular="projects/regular"))
        (root / "runner.json").write_text(json.dumps(cfg))
        hub.jobs = [(bot, n) for bot, count in (("linked", 5), ("regular", 8)) for n in range(count)]
        hub.done, hub.index, hub.finished = {}, 0, threading.Event()
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        runner = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                                  stdout=subprocess.DEVNULL)
        try:
            assert hub.finished.wait(32), (runner.poll(), hub.index, list(hub.done))
            observations = [json.loads(line) for line in (root / "seen").read_text().splitlines()]
            assert len(observations) == len(hub.jobs)
            for (bot, n), row in zip(hub.jobs, observations):
                short = bot == "regular" and n in (1, 5, 7)
                assert row["opening"] and row["folder"] == bot, (bot, n, row)
                assert row["short"] == short and row["full"] != short, (bot, n, row)
                assert row["resumed"] == ("synthetic-" + bot if n else "") and not row["leaked"], (bot, n, row)
                result = hub.done[bot + str(n)]
                assert result["outcome"] == "completed"
                assert result["session"]["kind"] == ("resumed" if n else "new")
            assert (hub.projects / "linked/rules.md").read_text().endswith("updated")
            assert (hub.projects / "outside").read_text().endswith("outside")
        finally:
            runner.terminate()
            assert runner.wait(timeout=10) == 0
            hub.shutdown()
    print("standing prompt identity, link refusal, changed and missing rule recovery passed")
