"""Check implementation observations against the pinned upstream TLA+ specifications."""
import json
import subprocess
import sys
from pathlib import Path


checker, formal, traces = map(lambda arg: Path(arg).resolve(), sys.argv[1:])
schedules = {
    "CodexReleaseHost": (
        "handoff", "lost-before-release", "lost-after-park", "lost-kept",
        "turn-running", "interrupt-ends", "interrupt-timeout",
    ),
    "RunnerUpdateDrain": ("normal", "decide-race", "drain"),
}
controls = {
    "CodexReleaseHost": (
        "NoKillOfActiveAttempt2", "NoEvictForeignSession", "NoParkedProcessKilled",
        "NeverParkWhileTurnStillRunning",
    ),
    "RunnerUpdateDrain": ("NoDoubleUpdaterLaunch", "NoClaimWhileUpdating", "FollowerStateConsistent"),
}


def verify(label, args, code=0, **expected):
    run = subprocess.run(
        [checker, *args], cwd=traces, capture_output=True, text=True, timeout=120,
    )
    # Emit only model names, invariant names and verdicts to CI.
    found = {}
    for line in run.stdout.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            found = item
    if run.returncode != code or any(found.get(k) != v for k, v in expected.items()):
        raise RuntimeError(
            f"{label} expected exit {code}, {expected}, got exit {run.returncode}, "
            f"status {found.get('status')}, invariant {found.get('name')}, line {found.get('line')}"
        )
    print(f"EveryState {label} exit {code}", flush=True)


def model(name):
    source = formal / f"{name}.tla"
    good = formal / f"{name}.cfg"
    bad = formal / f"{name}.broken.cfg"
    verify(name, ["-json", "-config", good, source], status="ok")
    # Isolate each promise so a different broken invariant cannot mask a regression.
    lines = bad.read_text(encoding="utf8").splitlines()
    keep = [line for line in lines if not line.lstrip().startswith("INVARIANT")]
    required = [word for line in lines if line.lstrip().startswith("INVARIANT")
                for word in line.split()[1:] if word != "TypeOK"]
    assert tuple(required) == controls[name]
    for promise in required:
        control = traces / f"{name}-{promise}.cfg"
        control.write_text("\n".join([*keep, f"INVARIANTS TypeOK {promise}", ""]), encoding="utf8")
        args = ["-json", "-config", control, source]
        label = f"{name} broken {promise}"
        if promise == "NeverParkWhileTurnStillRunning":
            verify(label, args, status="ok")
        else:
            verify(label, args, 12, status="invariant", name=promise)
    for case in schedules[name]:
        trace = traces / f"{name}-{case}.jsonl"
        args = ["conform", "-json", "-trace", trace]
        if case == "interrupt-ends":
            args.extend(["-hidden", "1"])
        verify(trace.stem, [*args, "-config", good, source])
        if case == "decide-race":
            verify(trace.stem + " broken", [*args, "-config", bad, source], 20, line=6)


for specification in schedules:
    model(specification)
