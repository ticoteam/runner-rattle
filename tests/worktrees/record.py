"""Direct exercise outcomes inside the measured worktree process."""
import importlib
import json
import os
from pathlib import Path
import time


def exercise(name, *args, method="exercise"):
    # A failure must propagate even if a caller is collecting other cases.
    started = time.monotonic()
    passed = False
    try:
        module = importlib.import_module(name)
        assert Path(module.__file__).resolve() == Path(__file__).resolve().with_name(name + ".py")
        getattr(module, method)(*args)
        passed = True
    finally:
        if os.getenv("GITHUB_ACTIONS") == "true":
            row = dict(run=os.environ["GITHUB_RUN_ID"], revision=os.environ["GITHUB_SHA"],
                       flavor=os.getenv("MEASURE_FLAVOR", "auxiliary"),
                       fixture=f"tests/worktrees/{name}.py", method=method,
                       passed=passed, elapsed_s=time.monotonic() - started)
            path = Path("measurements/worktree-cases.jsonl")
            path.parent.mkdir(exist_ok=True)
            with path.open("a") as out:
                print(json.dumps(row, sort_keys=True), file=out)
