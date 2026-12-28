#!/usr/bin/env bash
set -euo pipefail
bin=$(realpath "${1:?runner}")
ref=$(realpath "${2:?reference}")
test "$(git -C "$ref" rev-parse HEAD)" = c4cf6bd11319fd042c6d2156ad8bdc991ba35327
fail=0
test "$("$bin" --build-id)" = "$(python3 ci/stamp.py)"
test "$("$bin" --release)" = dev
test "$("$bin" --version)" = "tico-runner 0.5.4"
bash tests/delivery/test.sh "$bin" || fail=1
bash tests/lifecycle/run.sh "$bin" "$ref" || fail=1
python3 tests/providers/replay.py "$bin" "$ref/runner-rs/tests/fixtures" || fail=1
python3 tests/providers/children.py "$bin" || fail=1
python3 tests/turn/check.py "$bin" "$ref/runner-rs/src/testdata" || fail=1
python3 tests/worktrees/run.py "$bin" || fail=1
python3 tests/integration.py "$bin" || fail=1
python3 tests/negotiation.py "$bin" || fail=1
bash tests/services/run.sh "$bin" || fail=1
python3 tests/flight/check.py "$bin" || fail=1
python3 tests/integrations/check.py "$bin" || fail=1
python3 tests/scenarios.py "$bin" || fail=1
python3 tests/restart.py "$bin" || fail=1
python3 tests/disk/run.py "$bin" || fail=1
# Validate deterministic event counts without mixing diagnostic timing with Rattle results.
bash tests/delivery/run.sh "$bin" sim >/dev/null || fail=1
exit "$fail"
