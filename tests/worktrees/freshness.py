"""Fetch freshness for managed local checkouts.

published() counts a completed local publication as a fetch, and a failed
fetch or a withheld publication as nothing. busy() holds the checkout gate
across a pushed notice. slow() holds clones open beside the heartbeat.
Every remote is a generated folder in the same private temporary root.
"""
import fcntl
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time

from lanes import git
from restart import Endpoint

assert __debug__
PHASES = {"fetched_first", "fetch_skipped", "history_current", "history_local",
          "history_skipped", "history_unavailable"}
FIRST, SKIPPED = {"fetched_first"}, {"fetch_skipped"}
SEEN = r'''
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
here = pathlib.Path.cwd()
assert root.parent == pathlib.Path("/tmp") and root.name.startswith("runner-rattle-")
plan = json.loads((root / "plan.json").read_text())
assert here == root / "projects" / plan["folder"]

def record():
    names = sorted(item.name for item in here.iterdir() if item.is_file())
    (root / ("seen-" + plan["name"])).write_text(json.dumps(names))
'''
CLAUDE = SEEN + r'''
assert json.loads(sys.stdin.readline())["type"] == "user"
record()
if plan["write"]:
    (here / "memory").mkdir(exist_ok=True)
    (here / "memory/learnings.md").write_text("rewritten by " + plan["name"])
print(json.dumps(dict(type="system", subtype="init", session_id="fixture-" + plan["name"])), flush=True)
print(json.dumps(dict(type="result", result="synthetic", is_error=False)), flush=True)
sys.stdin.read()
'''
PI = SEEN + r'''
for line in sys.stdin:
    if json.loads(line).get("type") == "prompt":
        record()
        (root / ("prompt-" + plan["name"])).write_text(json.loads(line)["message"])
        print(json.dumps(dict(type="message_end", message=dict(role="assistant", content="ok"))), flush=True)
        print(json.dumps(dict(type="agent_settled")), flush=True)
'''


def host():
    """The ordinary supervisor, with local fetches traced and clones held."""
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    import supervisor

    assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
    root = Path(sys.argv[sys.argv.index("--root") + 1])
    action, capture = supervisor.Processes.action, supervisor.git_capture

    def trace(kind, folder):
        with (root / "trace").open("a") as rows:
            rows.write(f"{kind} {folder}\n")

    def observed(self, req):
        answer = action(self, req)
        if req["op"] == "git" and req["args"][:1] == ["fetch"]:
            trace("fetch", req["cwd"])
        return answer

    def held(proc, cancelled, *args, **options):
        if proc.args[1] == "clone":
            trace("clone", "start")
            end = time.monotonic() + 20
            while (root / "hold").exists() and not cancelled() and time.monotonic() < end:
                time.sleep(.01)
        result = capture(proc, cancelled, *args, **options)
        if proc.args[1] == "clone" and (root / "hold-receipt").exists():
            trace("clone", "finished")
            end = time.monotonic() + 15
            while (root / "hold-receipt").exists() and not cancelled() and time.monotonic() < end:
                time.sleep(.01)
            if (root / "fail-receipt").exists():
                return (1, *result[1:])
        return result

    supervisor.Processes.action = observed
    supervisor.git_capture = held
    return supervisor.main()


def wait(check, detail=lambda: ""):
    end = time.monotonic() + 15
    while not check():
        assert time.monotonic() < end, detail()
        time.sleep(.02)


class Hub(Endpoint):
    def do_GET(self):
        hub = self.server
        if not self.path.startswith("/api/v2/runners/me/events?"):
            return self.answer(hub.assigned if self.path.endswith("/runners/assignments") else [])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'id: 1\nevent: ready\ndata: {"seq":1}\n\n')
        self.wfile.flush()
        hub.stream.set()
        serial = 1
        while (item := hub.events.get(timeout=60)) is not None:
            serial += 1
            self.wfile.write(f"id: {serial}\nevent: runner\ndata: {json.dumps(item[0])}\n\n".encode())
            self.wfile.flush()
            item[1].set()

    def do_POST(self):
        hub = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path.endswith("/runners/heartbeat"):
            hub.bots.append(body["readiness"]["bots"])
            return self.answer(dict(turns_at_once=1, start_places=True))
        if self.path.endswith("/jobs/claim"):
            attempt, hub.requested = hub.requested, None
            return self.answer(dict(attempt=attempt) if attempt else {})
        if self.path.endswith("/start-place"):
            return self.answer(dict(reserved=True))
        if self.path.endswith("/renew"):
            return self.answer(dict(lease_seconds=90))
        if self.path.endswith("/events"):
            return self.answer(dict(ack_seq=body["events"][-1]["seq"]))
        if self.path.endswith("/complete"):
            hub.done[self.path.split("/")[-2]] = body["outcome"]
        self.answer({})


class Fixture:
    """One runner process and its loopback hub over a generated root."""

    def __init__(self, binary, name, bots, runtime, **settings):
        self.binary, self.name, self.runtime = binary, name, runtime
        self.settings, self.markers = settings, {}
        self.tmp = tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp")
        self.root = Path(self.tmp.name)
        (self.root / "fake").mkdir()
        (self.root / "projects").mkdir()
        (self.root / f"fake/{runtime}.py").write_text(CLAUDE if runtime == "claude" else PI)
        self.hub = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
        self.hub.assigned = [dict(runner_id=name, state="active", bot=bot, config=dict(runtime=runtime))
                             for bot in bots]
        self.hub.bots, self.hub.done, self.hub.requested = [], {}, None
        self.hub.stream, self.hub.events = threading.Event(), queue.Queue()

    def __enter__(self):
        return self

    def start(self):
        config = dict(projects_dir="projects", runner_id=self.name, token="synthetic", capacity=1,
                      sync_bots=True, synthetic_events=True,
                      url=f"http://127.0.0.1:{self.hub.server_port}", **self.settings)
        (self.root / "runner.json").write_text(json.dumps(config))
        self.thread = threading.Thread(target=self.hub.serve_forever, daemon=True)
        self.thread.start()
        self.proc = subprocess.Popen([sys.executable, Path(__file__).resolve(), "--root", self.root,
                                      "--binary", self.binary, "run"], stdout=subprocess.DEVNULL)
        assert self.hub.stream.wait(10), self.proc.poll()

    def __exit__(self, failure, *_):
        try:
            if hasattr(self, "proc"):
                (self.root / "hold").unlink(missing_ok=True)
                (self.root / "hold-receipt").unlink(missing_ok=True)
                self.proc.terminate()
                code = self.proc.wait(timeout=10)
                self.hub.events.put(None)
                self.hub.shutdown()
                self.thread.join(timeout=5)
                assert failure or code == 0, code
                if failure is None and self.markers:
                    self.check_markers()
        finally:
            self.hub.server_close()
            self.tmp.cleanup()

    def check_markers(self):
        rows = (self.root / f"state-{self.name}/flight.ndjson").read_text().splitlines()
        found = {row["attempt"]: set(row["phases"]) & PHASES for row in map(json.loads, rows)
                 if row["kind"] == "runner.turn"}
        assert found == self.markers, found

    def notify(self, kind, *bots):
        sent = threading.Event()
        self.hub.events.put((dict(kind=kind, bots=list(bots)), sent))
        assert sent.wait(5)

    def turn(self, name, bot, generation, expected, write=False, actor="human:fixture", shared=False,
             outcome="completed"):
        """Run one turn alone. Return the files its child found at the start."""
        self.markers[name] = expected
        (self.root / "plan.json").write_text(json.dumps(dict(name=name, folder="bot-" + bot, write=write)))
        config = dict(runtime=self.runtime)
        if shared:
            config["shared"] = True
        self.hub.requested = dict(
            id=name, bot=bot, lane="main", generation=generation, lease_seconds=90, prompt="fixture",
            config=config,
            conversation=dict(id="c-" + name, kind="chat", room_key="chat:" + name),
            message=dict(id="request-" + name, body="fixture", from_actor=actor))
        self.notify("work", bot)
        wait(lambda: name in self.hub.done, lambda: (name, self.proc.poll(), self.hub.done))
        assert self.hub.done[name] == outcome, self.hub.done
        assert not (self.root / f"projects/bot-{bot}/.git/FETCH_HEAD").exists()
        time.sleep(.2)
        seen = self.root / ("seen-" + name)
        if outcome != "completed":
            assert not seen.exists()
            return set()
        return set(json.loads(seen.read_text()))

    def traced(self, row):
        path = self.root / "trace"
        return path.read_text().splitlines().count(row) if path.exists() else 0

    def fetched(self, bot, count):
        """Wait for an expected fetch, then check that no other one ran."""
        row = f"fetch projects/bot-{bot}"
        wait(lambda: self.traced(row) >= count, lambda: (row, self.traced(row), count))
        time.sleep(.1)
        assert self.traced(row) == count, (row, self.traced(row), count)

    def says(self, bot, field, text):
        rows = self.hub.bots[-1].get(bot, {}).get(field) or [] if self.hub.bots else []
        return any(text in row for row in rows)

    def revision(self, leaf, name="HEAD"):
        return git(self.root, leaf, "rev-parse", name).strip()

    def commit(self, leaf, name):
        path = self.root / "projects" / leaf / name
        path.write_text(name + "\n")
        git(self.root, leaf, "add", "--", name)
        git(self.root, leaf, "commit", "-qm", name)
        return self.revision(leaf)

    def seed(self, leaf):
        (self.root / "projects" / leaf).mkdir(parents=True)
        git(self.root, leaf, "init", "-q", "-b", "main")
        return self.commit(leaf, "AGENT.md")


def published(binary):
    leaf, receiver = "bot-ops", ".rattle-published/bot-ops"
    source = "projects/" + receiver
    with Fixture(binary, "fresh", ["ops"], "claude", repos=dict(ops="projects/bot-ops"),
                 bot_sources=dict(ops=source), synthetic_turn_fetch=True, synthetic_note_commits=True,
                 synthetic_session_checkouts=True, synthetic_session_waits=True,
                 synthetic_initial_publication=True) as f:
        root = f.root
        seed = f.seed(leaf)
        base, bare = root / "projects" / leaf, root / "projects" / receiver
        bare.mkdir(parents=True)
        git(root, receiver, "init", "-q", "--bare", "-b", "main")
        git(root, receiver, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--",
            "../../" + leaf, "refs/heads/main:refs/heads/main")
        admin, dest = (base / ".git").stat(), bare.stat()
        owner = dict(runner="fresh", bot="ops", admin=f"{admin.st_dev}-{admin.st_ino}")
        (base / ".git/rattle-notes").write_text(json.dumps(owner))
        for folder in (base / ".git", bare):
            (folder / "rattle-publish").write_text(
                json.dumps(dict(owner, destination=f"{dest.st_dev}-{dest.st_ino}")))
        mark = base / ".git/rattle-managed"
        mark.write_text(f"{source}\n{seed}\n")
        other = "../elsewhere"
        git(root, receiver, "clone", "-q", "--no-local", "--", ".", str(root / "elsewhere"))

        def push(name):
            git(root, other, "pull", "-q", "--ff-only", "origin", "main")
            head = f.commit(other, name)
            git(root, other, "push", "-q", "origin", "HEAD:main")
            return head

        def marked():
            return mark.read_text() == f"{source}\n{f.revision(leaf)}\n"

        def staged(head):
            wait(lambda: f.revision(leaf, "refs/rattle/fetched") == head, lambda: head)

        f.start()
        # A turn publishes its notes. The next chat relies on that push and
        # fetches behind it. The chat after that starts on what it brought.
        f.turn("publish", "ops", 1, FIRST, write=True)
        sent = f.revision(leaf)
        assert sent != seed and f.revision(receiver, "refs/heads/main") == sent and marked()
        f.fetched("ops", 1)
        late = push("late.md")
        assert "late.md" not in f.turn("reuse", "ops", 1, SKIPPED)
        staged(late)
        f.fetched("ops", 2)
        assert f.revision(leaf) == sent
        assert "late.md" in f.turn("next", "ops", 1, SKIPPED)
        assert f.revision(leaf) == late and marked()
        f.fetched("ops", 3)

        # Nobody waits for a peer's turn, so it always fetches first.
        push("peer.md")
        assert "peer.md" in f.turn("peer", "ops", 1, FIRST, actor="bot:peer")
        f.fetched("ops", 4)

        # A pushed notice ends the window that the last turn opened.
        hinted = push("hinted.md")
        f.notify("pushed", "ops")
        staged(hinted)
        f.fetched("ops", 5)
        assert "hinted.md" in f.turn("hinted", "ops", 1, SKIPPED)
        f.fetched("ops", 6)

        # A fetch that fails keeps nothing. The next chat fetches again.
        later = push("later.md")
        bare.rename(root / "gone")
        assert "later.md" not in f.turn("broken", "ops", 2, FIRST)
        wait(lambda: f.says("ops", "warnings", "Local checkout kept"), lambda: f.hub.bots[-1])
        assert f.revision(leaf) == hinted
        f.fetched("ops", 6)
        (root / "gone").rename(bare)
        assert "later.md" in f.turn("recovered", "ops", 2, FIRST)
        assert f.revision(leaf) == later and marked()
        wait(lambda: not f.says("ops", "warnings", "Local checkout"), lambda: f.hub.bots[-1])
        f.fetched("ops", 7)

        # A withheld publication does not count, and its commit stays. The
        # fetch behind the turn finds local work and forgets the window.
        with (root / "projects/.rattle-publish-permit").open("ab") as permit:
            fcntl.flock(permit, fcntl.LOCK_EX)
            f.turn("held", "ops", 2, SKIPPED, write=True)
        kept = f.revision(leaf)
        assert kept != later and f.revision(receiver, "refs/heads/main") == later and not marked()
        f.fetched("ops", 8)

        # This turn's own fetch is refused too. Only the publication it then
        # completes lets the following chat start without fetching.
        f.turn("retry", "ops", 2, FIRST)
        assert f.revision(leaf) == f.revision(receiver, "refs/heads/main") == kept and marked()
        f.fetched("ops", 9)
        last = push("last.md")
        assert "last.md" not in f.turn("relied", "ops", 2, SKIPPED)
        staged(last)
        f.fetched("ops", 10)

        # An exit between publishing and marking leaves an older mark. The
        # receiver holds HEAD, so the next fetch repairs it and advances.
        mark.write_text(f"{source}\n{later}\n")
        assert "last.md" in f.turn("repaired", "ops", 3, FIRST)
        assert f.revision(leaf) == last and marked()
        f.fetched("ops", 11)
        assert not git(root, leaf, "remote") and not git(root, receiver, "remote")
        assert git(root, leaf, "status", "--porcelain", "--ignored") == ""
    print("publication as a fetch, pushed notice, failed fetch, withheld notes and mark repair passed")


def busy(binary):
    leaf, source = "bot-demo", "source"
    with Fixture(binary, "busy", ["demo"], "pi", repos=dict(demo="projects/bot-demo"),
                 bot_sources=dict(demo="projects/source"), synthetic_turn_fetch=True) as f:
        head = f.seed(source)
        git(f.root, source, "clone", "-q", "--no-local", "--", ".", "../" + leaf)
        git(f.root, leaf, "remote", "remove", "origin")
        admin = f.root / "projects" / leaf / ".git"
        (admin / "rattle-managed").write_text(f"projects/{source}\n{head}\n")
        f.start()
        f.turn("first", "demo", 1, FIRST)
        f.fetched("demo", 1)
        late = f.commit(source, "late.md")
        with (admin / "tico-lock-recovery").open("ab") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            f.notify("pushed", "demo")
            wait(lambda: f.says("demo", "warnings", "could not fast-forward"), lambda: f.hub.bots[-1])
            f.fetched("demo", 1)
            assert f.revision(leaf, "refs/rattle/fetched") == f.revision(leaf) == head
        # The skipped refresh left no window for this chat to rely on.
        assert "late.md" in f.turn("freed", "demo", 1, FIRST)
        assert f.revision(leaf) == late
        f.fetched("demo", 2)
        wait(lambda: not f.says("demo", "warnings", "could not fast-forward"), lambda: f.hub.bots[-1])
    print("busy checkout left unfetched and refreshed once free passed")


def heal(binary):
    """Repair only missing instructions on an idle runner-owned checkout."""
    leaf, source = "bot-demo", "source"
    for case in ("aside", "missing", "relative", "saved", "busy", "returned"):
        with Fixture(binary, "heal-" + case, ["demo"], "pi", repos=dict(demo="projects/bot-demo"),
                     bot_sources=dict(demo="projects/source")) as f:
            f.seed(source)
            initial = f.commit(source, "keep.md")
            if case == "busy":
                git(f.root, source, "rm", "-q", "AGENT.md")
                git(f.root, source, "commit", "-qm", "temporarily absent")
                initial = f.revision(source)
            git(f.root, source, "clone", "-q", "--no-local", "--", ".", "../" + leaf)
            git(f.root, leaf, "remote", "remove", "origin")
            tree = f.root / "projects" / leaf
            inode = tree.stat().st_ino
            admin = tree / ".git"
            mark = admin / "rattle-managed"
            mark.write_text(f"projects/{source}\n{initial}\n")
            instructions = tree / "AGENT.md"
            copies = lambda: list(tree.parent.glob(leaf + ".set-aside-*"))
            if case == "busy":
                restored = f.commit(source, "AGENT.md")
                with (admin / "tico-lock-recovery").open("ab") as gate:
                    fcntl.flock(gate, fcntl.LOCK_EX)
                    f.start()
                    wait(lambda: f.says("demo", "warnings", "Checkout busy"), lambda: f.hub.bots[-1:])
                    assert not instructions.exists() and not f.traced("fetch projects/bot-demo")
                    assert not copies() and not f.traced("clone start")
                wait(lambda: instructions.is_file() and not f.says("demo", "warnings", "Checkout busy"))
                assert f.revision(leaf) == restored and tree.stat().st_ino == inode
                assert not copies() and not f.traced("clone start")
                f.fetched("demo", 1)
                continue

            if case == "relative":
                task = f.root / "tasks/t1/bot-demo"
                task.parent.mkdir(parents=True)
                git(f.root, leaf, "worktree", "add", "-q", "-b", "task/t1", str(task))
                (admin / "worktrees/bot-demo/gitdir").write_text("../../../../../tasks/t1/bot-demo/.git\n")
            git(f.root, leaf, "rm", "-q", "AGENT.md")
            git(f.root, leaf, "commit", "-qm", "local wipe")
            tip = f.revision(leaf)
            assert tip != initial
            (admin / "info").mkdir(exist_ok=True)
            (admin / "info/exclude").write_text("private.txt\n")
            drafts = {"scratch.txt": b"keep this\n", "private.txt": b"\xff\x00draft"}
            for name, data in drafts.items():
                (tree / name).write_bytes(data)
            if case == "saved":
                git(f.root, leaf, "update-ref", "refs/rattle/wip/t1", tip)
                git(f.root, leaf, "pack-refs", "--all")
            if case == "missing":
                git(f.root, source, "rm", "-q", "AGENT.md")
                git(f.root, source, "commit", "-qm", "absent upstream too")
            if case == "returned":
                (f.root / "hold-receipt").touch()
            f.start()
            if case == "returned":
                wait(lambda: f.traced("clone finished"))
                instructions.write_bytes(b"new instructions during checkout")
                (f.root / "hold-receipt").unlink()
            if case == "aside":
                wait(lambda: instructions.is_file() and len(copies()) == 1, lambda: f.hub.bots[-1:])
                old, = copies()
                assert f.revision(leaf) == initial and tree.stat().st_ino != inode
                assert mark.read_text() == f"projects/{source}\n{initial}\n"
                assert instructions.read_bytes() == b"AGENT.md\n"
                assert all(not (tree / name).exists() for name in drafts)
                assert not (old / "AGENT.md").exists()
            else:
                warning = "task worktrees" if case in ("relative", "saved") else "safely repair"
                wait(lambda: f.says("demo", "warnings", warning), lambda: f.hub.bots[-1:])
                assert not copies()
                old = tree
                if case == "relative":
                    assert git(f.root, str(task), "rev-parse", "HEAD").strip() == initial
                if case == "saved":
                    assert f.revision(leaf, "refs/rattle/wip/t1") == tip
                if case == "returned":
                    assert instructions.read_bytes() == b"new instructions during checkout"
                else:
                    assert not instructions.exists()
            assert old.stat().st_ino == inode and f.revision(old.name) == tip
            assert all((old / name).read_bytes() == data for name, data in drafts.items())
            assert f.traced("clone start") == int(case not in ("relative", "saved"))
    print("idle checkout healing, set-aside history, saved work and concurrent instructions passed", flush=True)


def dirty(binary):
    leaf, source = "bot-demo", "source"
    draft = b"unrelated edit\r\nno final newline"
    for case in ("unrelated", "overlap", "staged", "ignored", "hidden", "default"):
        with Fixture(binary, "dirty-" + case, ["demo"], "pi", repos=dict(demo="projects/bot-demo"),
                     bot_sources=dict(demo="projects/source"), synthetic_dirty_fetch=case != "default") as f:
            f.seed(source)
            head = f.commit(source, "notes.md")
            git(f.root, source, "clone", "-q", "--no-local", "--", ".", "../" + leaf)
            git(f.root, leaf, "remote", "remove", "origin")
            tree = f.root / "projects" / leaf
            admin = tree / ".git"
            mark = admin / "rattle-managed"
            mark.write_text(f"projects/{source}\n{head}\n")
            (tree / "notes.md").write_bytes(draft)
            if case == "staged":
                git(f.root, leaf, "add", "--", "notes.md")
                (tree / "notes.md").write_bytes(b"second version\n")
            elif case == "ignored":
                (admin / "info").mkdir(exist_ok=True)
                (admin / "info/exclude").write_text("late.md\n")
                (tree / "late.md").write_bytes(b"ignored notes\n")
            elif case == "hidden":
                git(f.root, leaf, "update-index", "--assume-unchanged", "notes.md")

            def state():
                paths = ("notes.md", "late.md")
                files = {p: (tree / p).read_bytes() for p in paths if (tree / p).exists()}
                return (git(f.root, leaf, "status", "--porcelain", "--ignored", "--", *paths),
                        git(f.root, leaf, "ls-files", "-s", "--", *paths), files, mark.read_bytes())

            before = state()
            f.start()
            wait(lambda: f.hub.bots)
            if case == "overlap":
                (f.root / "projects/source/notes.md").write_text("incoming\n")
                git(f.root, source, "commit", "-qam", "overlap")
            late = f.commit(source, "late.md")
            f.notify("pushed", "demo")
            if case == "unrelated":
                wait(lambda: mark.read_text().endswith(late + "\n"), lambda: f.hub.bots[-1])
                assert f.revision(leaf) == late
                assert state()[0] == before[0] and state()[2] == {"notes.md": draft, "late.md": b"late.md\n"}
                assert git(f.root, leaf, "diff", "--cached", "--name-only").strip() == ""
            else:
                wait(lambda: f.says("demo", "warnings", "could not fast-forward"), lambda: f.hub.bots[-1])
                assert f.revision(leaf) == head and state() == before, case
            assert git(f.root, leaf, "symbolic-ref", "--short", "HEAD").strip() == "main"
        print("idle fast-forward with local changes:", case)


def slow(binary):
    waiting, failed = "being downloaded to this computer", "Could not fetch a complete local bot checkout"
    with Fixture(binary, "slow", ["slow", "lost"], "pi", synthetic_background_fetch=True,
                 bot_sources=dict(slow="projects/source", lost="projects/empty")) as f:
        head = f.seed("source")
        # A repository without a commit clones, but has no revision to use.
        (f.root / "projects/empty").mkdir()
        git(f.root, "empty", "init", "-q", "-b", "main")
        place = f.root / "projects/bot-slow"
        (f.root / "hold").touch()
        f.start()

        def beat():
            count = len(f.hub.bots)
            f.notify("worktrees")
            wait(lambda: len(f.hub.bots) > count, lambda: (count, f.proc.poll()))

        wait(lambda: all(f.says(bot, "problems", waiting) for bot in ("slow", "lost")), lambda: f.hub.bots[-1:])
        wait(lambda: f.traced("clone start") == 2, lambda: f.traced("clone start"))
        # Heartbeats go on beside the downloads and start no second one.
        for _ in range(2):
            beat()
            assert all(f.says(bot, "problems", waiting) for bot in ("slow", "lost")), f.hub.bots[-1]
        assert f.traced("clone start") == 2 and not place.exists()

        # Each end asks for the heartbeat that carries its answer.
        (f.root / "hold").unlink()
        wait(lambda: not f.says("slow", "problems", "download") and f.says("lost", "problems", failed),
             lambda: f.hub.bots[-1])
        assert not f.says("slow", "problems", failed) and f.revision("bot-slow") == head
        assert (place / ".git/rattle-managed").read_text() == f"projects/source\n{head}\n"
        assert not git(f.root, "bot-slow", "remote")
        assert not (f.root / "projects/bot-lost").exists() and not any((f.root / ".rattle-fetch").iterdir())
        # Inside the retry window the recorded answer comes back alone.
        beat()
        assert f.says("lost", "problems", failed) and f.traced("clone start") == 2
    print("slow local downloads beside the heartbeat, placement and failure answer passed")


def interrupted_clone(binary):
    """Never reuse a partial stage or discard its replacement on late exit."""
    failed = "Could not fetch a complete local bot checkout"
    for case in ("restart", "replacement", "occupied", "inner", "inner-draft", "inner-failed", "draft", "commit"):
        with Fixture(binary, "clone-" + case, ["demo"], "pi", synthetic_background_fetch=True,
                     bot_sources=dict(demo="projects/source")) as f:
            head = f.seed("source")
            staging = f.root / ".rattle-fetch"
            old = staging / "stage-1"
            (old / "repo/.git").mkdir(parents=True)
            draft = old / "unfinished"
            draft.write_bytes(b"preserve interrupted state")
            dest = f.root / "projects/bot-demo"
            gate = f.root / "hold-receipt"
            gate.touch()
            f.start()
            wait(lambda: f.traced("clone finished") == 1, lambda: f.hub.bots[-1:])
            stage, = [p for p in staging.iterdir() if p != old]
            repo = stage / "repo"
            assert (repo / "AGENT.md").is_file() and not dest.exists()
            parent_id = stage.stat().st_ino
            repo_id = repo.stat().st_ino
            if case == "replacement":
                stage.rename(f.root / "moved")
                stage.mkdir()
                (stage / "unrelated").write_bytes(b"keep")
            elif case == "occupied":
                dest.mkdir()
                (dest / "unrelated").write_bytes(b"keep")
            elif case.startswith("inner"):
                repo.rename(f.root / "saved")
                # This is a valid clean clone which would pass a status-only check.
                git(f.root, "source", "clone", "-q", "--no-local", "--", ".", str(repo))
                assert repo.stat().st_ino != repo_id
                if case != "inner":
                    (repo / "draft").write_bytes(b"unpublished\x00work")
                if case == "inner-failed":
                    (f.root / "fail-receipt").touch()
            elif case in ("draft", "commit"):
                (repo / "draft").write_bytes(b"unpublished\x00work")
                if case == "commit":
                    git(f.root, repo, "add", "draft")
                    git(f.root, repo, "commit", "-qm", "unpublished")
                    saved = git(f.root, repo, "rev-parse", "HEAD").strip()
                    assert saved != head and not git(f.root, repo, "status", "--porcelain")
            gate.unlink()
            if case.startswith("inner") or case in ("draft", "commit"):
                wait(lambda: f.says("demo", "problems", failed), lambda: f.hub.bots[-1:])
                assert not dest.exists() and stage.stat().st_ino == parent_id
                assert (repo / "AGENT.md").read_text() == "AGENT.md\n"
                assert not (repo / ".git/rattle-managed").exists()
                if case.startswith("inner"):
                    assert (f.root / "saved").stat().st_ino == repo_id
                    assert git(f.root, repo, "remote").strip() == "origin"
                if case != "inner":
                    assert (repo / "draft").read_bytes() == b"unpublished\x00work"
                if case == "commit":
                    assert git(f.root, repo, "rev-parse", "HEAD").strip() == saved
            elif case == "replacement":
                wait(lambda: f.says("demo", "problems", failed), lambda: f.hub.bots[-1:])
                assert not dest.exists() and (stage / "unrelated").read_bytes() == b"keep"
                assert (f.root / "moved/repo/AGENT.md").is_file()
            else:
                wait(lambda: not stage.exists(), lambda: f.hub.bots[-1:])
                if case == "occupied":
                    assert (dest / "unrelated").read_bytes() == b"keep" and not (dest / ".git").exists()
                else:
                    assert f.revision("bot-demo") == head and (dest / "AGENT.md").is_file()
                    assert (dest / ".git/rattle-managed").read_text() == f"projects/source\n{head}\n"
            assert draft.read_bytes() == b"preserve interrupted state"
            assert f.traced("clone start") == 1
    print("interrupted clone, late stage replacement and occupied destination passed")


def divergence(binary):
    leaf, source = "bot-demo", "source"
    with Fixture(binary, "divergence", ["demo"], "pi", repos=dict(demo="projects/bot-demo"),
                 bot_sources=dict(demo="projects/source"), synthetic_turn_fetch=True) as f:
        seed = f.seed(source)
        git(f.root, source, "clone", "-q", "--no-local", "--", ".", "../" + leaf)
        git(f.root, leaf, "remote", "remove", "origin")
        tree = f.root / "projects" / leaf
        marker = tree / ".git/rattle-managed"
        marker.write_text(f"projects/source\n{seed}\n")
        for folder in (leaf, source):
            (f.root / "projects" / folder / "AGENT.md").write_text(folder + "\n")
            git(f.root, folder, "commit", "-qam", "synthetic-change-" + folder)
        local, peer = f.revision(leaf), f.commit(source, "notes.md")
        f.start()
        wait(lambda: f.hub.bots, lambda: f.hub.bots)
        for name in ("own", "shared"):
            f.turn(name, "demo", name, FIRST, shared=name == "shared")
            prompt = (f.root / ("prompt-" + name)).read_text()
            if name == "own":
                assert "checkout bot-demo has diverged" in prompt
                assert "Local-only commits 1. Source-only commits 2. Both sides changed AGENT.md." in prompt
                assert prompt.index("has diverged") < prompt.index("You are ")
            else:
                assert "both the shared checkout and its source changed AGENT.md" in prompt
                assert "has diverged" not in prompt and "Local-only commits" not in prompt
            assert "synthetic-change-" not in prompt
            assert f.revision(leaf) == local and f.revision(source) == peer
            assert marker.read_text() == f"projects/source\n{seed}\n"
            assert (tree / "AGENT.md").read_bytes() == b"bot-demo\n"
            assert not (tree / "notes.md").exists()
            assert not any((tree / ".git" / part).exists() for part in ("rebase-merge", "rebase-apply", "MERGE_HEAD"))
    print("divergent checkout, owner-only counts and shared instruction warning passed")


def shared(binary):
    """Reinspect a shared checkout between messages in the same generation."""
    leaf, source = "bot-demo", "source"
    with Fixture(binary, "shared", ["demo"], "pi", repos=dict(demo="projects/bot-demo"),
                 bot_sources=dict(demo="projects/source"), synthetic_turn_fetch=True) as f:
        seed = f.seed(source)
        git(f.root, source, "clone", "-q", "--no-local", "--", ".", "../" + leaf)
        git(f.root, leaf, "remote", "remove", "origin")
        tree = f.root / "projects" / leaf
        marker = tree / ".git/rattle-managed"
        marker.write_text(f"projects/source\n{seed}\n")
        advanced = f.commit(source, "notes.md")
        f.start()
        wait(lambda: f.hub.bots, lambda: f.hub.bots)
        assert "notes.md" in f.turn("advance", "demo", "one", FIRST, shared=True)
        assert f.revision(leaf) == advanced
        warning = "the shared checkout has uncommitted changes or ignored files"
        assert warning not in (f.root / "prompt-advance").read_text()
        draft = tree / "notes.md"
        original = draft.read_bytes()
        draft.write_bytes(b"synthetic-private-draft\r\n")
        later = f.commit(source, "later.md")
        assert "later.md" not in f.turn("preserve", "demo", "one", FIRST, shared=True)
        prompt = (f.root / "prompt-preserve").read_text()
        assert warning in prompt and "synthetic-private-draft" not in prompt
        assert draft.read_bytes() == b"synthetic-private-draft\r\n"
        assert f.revision(leaf) == advanced and f.revision(source) == later
        assert marker.read_text() == f"projects/source\n{advanced}\n"
        draft.write_bytes(original)
        assert "later.md" in f.turn("recovered", "demo", "one", FIRST, shared=True)
        assert warning not in (f.root / "prompt-recovered").read_text()
        assert f.revision(leaf) == later and not git(f.root, leaf, "status", "--porcelain")
    print("shared checkout fresh advance, intervening draft and recovery passed")


def exercise(binary):
    published(binary)
    busy(binary)
    heal(binary)
    dirty(binary)
    divergence(binary)
    shared(binary)
    slow(binary)
    interrupted_clone(binary)


if __name__ == "__main__":
    if "--root" in sys.argv:
        sys.exit(host())
    exercise(Path(sys.argv[1]).resolve())
