# The worker and a helper in its own session share one advisory lock. The next
# worker for the same bot can take it only when both have gone.
CHILD = r'''
import fcntl, json, os, signal, sys, time
from pathlib import Path

folder = Path(__file__).parent
bot = os.environ["HUB_BOT"]
label = Path(os.environ["TICO_LEASE_FILE"])
closes = (folder / "closes").exists()
signal.signal(signal.SIGTERM, signal.SIG_IGN)
held = (folder / (bot + ".held")).open("a")
fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

read, ready = os.pipe()
helper = os.fork()
if helper == 0:
    os.setsid()
    for fd in (0, 1, 2, read):
        os.close(fd)
    os.write(ready, b"1")
    os.close(ready)
    while True:
        signal.pause()
os.close(ready)
assert os.read(read, 1) == b"1"
os.close(read)

def note(kind, *values):
    with (folder / "trace").open("a") as trace:
        print(json.dumps([bot, kind, os.getpid(), *values]), file=trace)

def emit(**row):
    print(json.dumps(row), flush=True)

note("start", helper)
thread = ""
for line in sys.stdin:
    row = json.loads(line)
    op, args = row["method"], row.get("params", {})
    if op == "initialize":
        emit(id=row["id"], result={})
    elif op == "initialized":
        continue
    elif op in ("thread/start", "thread/resume"):
        thread = bot + "-session"
        assert op == "thread/start" or args["threadId"] == thread
        note("thread", op)
        emit(id=row["id"], result=dict(thread=dict(id=thread)))
    elif op == "turn/start":
        name = args["input"][0]["text"].split()[-1]
        assert args["threadId"] == thread and label.read_text() == "fixture-" + name
        note("prompt", name)
        if (folder / "check-slot").exists():
            slot = Path(os.environ["TICO_FIXTURE_CODEX_SLOT"])
            assert slot.parent == Path("state-kept")
            marker = folder.parent / slot / "fixture-format"
            assert marker.read_text() == "attempt"
            note("slot", name, slot.name, marker.stat().st_ino)
        emit(id=row["id"], result=dict(turn=dict(id=name)))
        emit(method="turn/started", params=dict(threadId=thread, turn=dict(id=name)))
        if closes and name == "first":
            os.close(1)
            continue
        while not (folder / (name + ".go")).exists():
            time.sleep(.01)
        # Nothing an earlier attempt did meanwhile can change this label.
        assert label.read_text() == "fixture-" + name
        emit(method="turn/completed", params=dict(threadId=thread, turn=dict(id=name, status="completed")))
    else:
        assert closes and op == "turn/interrupt"
        note("interrupt", args["turnId"])
note("eof", label.read_text())
while True:
    signal.pause()
'''
