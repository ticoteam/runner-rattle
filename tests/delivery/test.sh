#!/usr/bin/env bash
# A real SIGKILL between request serialization and receiving the answer.
set -euo pipefail
python3 - "${1:?expected runner binary}" <<'PY'
import json
import select
import subprocess
import sys
import tempfile

binary = sys.argv[1]
with tempfile.TemporaryDirectory() as directory:
    subprocess.run([binary, "--delivery", "selftest", directory], check=True, timeout=120)
with tempfile.TemporaryDirectory() as directory:
    child = subprocess.Popen([binary, "--delivery", "crash", directory], stdout=subprocess.PIPE)
    try:
        if not select.select([child.stdout], [], [], 10)[0]:
            raise RuntimeError("no in-flight request")
        original = child.stdout.readline()
        key, body = original.split(b" ", 1)
        assert key == b"events:crash:1:1"
        assert json.loads(body) == {"events": [{"kind": "delta", "payload": {"text": "synthetic"}, "seq": 1}]}
        child.kill()
        assert child.wait(timeout=5) == -9
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    replay = subprocess.check_output([binary, "--delivery", "restart", directory], timeout=10)
    assert replay == original, "changed replay after kill"
    print("delivery SIGKILL replay passed")
PY
