"""Record direct calls inside a fixture process without a second resource charge."""
import json
import os
from pathlib import Path
import sys
import time


def record(function, *args, variant=""):
    module = sys.modules[function.__module__]
    source = Path(module.__file__).resolve()
    assert source.parent.parent == Path(__file__).resolve().parent and source.suffix == ".py"
    assert getattr(module, function.__name__) is function
    name = function.__name__ + ("/" + variant if variant else "")
    passed = False
    started = time.monotonic()
    try:
        result = function(*args)
        # The nested afterwatch driver aggregates errors into an exit code.
        passed = (type(result) is int and result == 0) if name == "main" else True
        return result
    finally:
        if os.getenv("GITHUB_ACTIONS") == "true":
            row = dict(run=os.environ["GITHUB_RUN_ID"], revision=os.environ["GITHUB_SHA"],
                       flavor=os.getenv("MEASURE_FLAVOR", "auxiliary"),
                       fixture=source.relative_to(source.parents[2]).as_posix(),
                       method=name, passed=passed, elapsed_s=time.monotonic() - started)
            path = Path("measurements/fixture-calls.jsonl")
            path.parent.mkdir(exist_ok=True)
            with path.open("a") as out:
                print(json.dumps(row, sort_keys=True), file=out)
