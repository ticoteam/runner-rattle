#!/usr/bin/env bash
set -euo pipefail
bin=$(realpath "${1:?runner}")
ref=$(realpath "${2:?reference}")
test "$(git -C "$ref" rev-parse HEAD)" = c4cf6bd11319fd042c6d2156ad8bdc991ba35327
fail=0
python3 ci/resources.py pipes python3 tests/pipes.py || fail=1
python3 ci/resources.py reap python3 tests/reap/run.py "$bin" || fail=1
if [[ ${DIALECT_LANE:-all} != core ]]; then
    python3 ci/resources.py wire /usr/bin/python3 tests/wire.py "$bin" "$ref" || fail=1
fi
test "$("$bin" --build-id)" = "$(python3 ci/stamp.py)"
test "$("$bin" --release)" = dev
test "$("$bin" --version)" = "tico-runner 0.5.4"
python3 ci/resources.py delivery bash tests/delivery/test.sh "$bin" || fail=1
python3 ci/resources.py models bash tests/lifecycle/run.sh "$bin" "$ref" || fail=1
python3 ci/resources.py providers python3 tests/providers/replay.py "$bin" "$ref/runner-rs/tests/fixtures" || fail=1
python3 ci/resources.py children python3 tests/providers/children.py "$bin" || fail=1
python3 ci/resources.py resume python3 tests/providers/restart.py "$bin" || fail=1
python3 ci/resources.py threads python3 tests/providers/threads.py "$bin" || fail=1
python3 ci/resources.py prompts python3 tests/providers/prompts.py "$bin" || fail=1
python3 ci/resources.py side python3 tests/providers/side.py "$bin" || fail=1
python3 ci/resources.py afterwatch python3 tests/afterwatch/run.py "$bin" || fail=1
python3 ci/resources.py isolation python3 tests/isolation/run.py "$bin" || fail=1
python3 ci/resources.py health python3 tests/health.py "$bin" || fail=1
python3 ci/resources.py capacity python3 tests/providers/capacity.py "$bin" || fail=1
python3 ci/resources.py turn python3 tests/turn/check.py "$bin" "$ref/runner-rs/src/testdata" || fail=1
python3 ci/resources.py worktrees python3 tests/worktrees/run.py "$bin" || fail=1
python3 ci/resources.py repositories python3 tests/repositories/run.py "$bin" || fail=1
python3 ci/resources.py accounts bash tests/accounts/run.sh "$bin" || fail=1
python3 ci/resources.py material python3 tests/material/check.py "$bin" || fail=1
python3 ci/resources.py integration python3 tests/integration.py "$bin" || fail=1
python3 ci/resources.py negotiation python3 tests/negotiation.py "$bin" || fail=1
python3 ci/resources.py services bash tests/services/run.sh "$bin" || fail=1
python3 ci/resources.py flight python3 tests/flight/check.py "$bin" || fail=1
python3 ci/resources.py diagnostics python3 tests/flight/diagnostics.py "$bin" || fail=1
python3 ci/resources.py capture python3 tests/flight/stream.py "$bin" || fail=1
python3 ci/resources.py integrations python3 tests/integrations/check.py "$bin" || fail=1
python3 ci/resources.py scenarios python3 tests/scenarios.py "$bin" || fail=1
python3 ci/resources.py restart python3 tests/restart.py "$bin" || fail=1
python3 ci/resources.py outage python3 tests/outage.py "$bin" || fail=1
python3 ci/resources.py state python3 tests/state/run.py "$bin" "$ref" || fail=1
python3 ci/resources.py voice python3 tests/voice/check.py "$bin" || fail=1
python3 ci/resources.py disk python3 tests/disk/run.py "$bin" || fail=1
# Validate deterministic event counts without mixing diagnostic timing with Rattle results.
python3 ci/resources.py pacing-sanity bash tests/delivery/run.sh "$bin" sim >/dev/null || fail=1
exit "$fail"
