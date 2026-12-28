#!/usr/bin/env bash
set -euo pipefail
bin=$(realpath "${1:?runner}")
ref=$(realpath "${2:?reference}")
test "$(git -C "$ref" rev-parse HEAD)" = c4cf6bd11319fd042c6d2156ad8bdc991ba35327
fail=0
phase() {
    local assigned=$1
    shift
    if [[ ${DIALECT_LANE:-all} == all || ${DIALECT_LANE:-all} == "$assigned" ]]; then
        python3 ci/resources.py "$@"
    fi
}
# Compile fixtures without importing or executing their top-level code.
# A broken late import must not hide syntax errors in another test module.
phase core fixture-syntax python3 -m compileall -q -j 1 -f ci tests sqlite_bridge.py supervisor.py || fail=1
phase core pipes python3 tests/pipes.py "$bin" || fail=1
phase core reap python3 tests/reap/run.py "$bin" || fail=1
phase core build-id python3 tests/build_id.py "$bin" || fail=1
if [[ ${DIALECT_LANE:-all} == all ]]; then
    python3 ci/resources.py wire /usr/bin/python3 tests/wire.py "$bin" "$ref" || fail=1
    python3 ci/resources.py disk-traffic /usr/bin/python3 tests/disk/traffic.py "$bin" "$ref" || fail=1
fi
test "$("$bin" --build-id)" = "$(python3 ci/stamp.py)"
test "$("$bin" --release)" = dev
test "$("$bin" --version)" = "tico-runner 0.5.4"
phase core delivery bash tests/delivery/test.sh "$bin" || fail=1
phase storage config-retry python3 tests/delivery/config_retry.py "$bin" || fail=1
phase core models bash tests/lifecycle/run.sh "$bin" "$ref" || fail=1
phase core providers python3 tests/providers/replay.py "$bin" "$ref/runner-rs/tests/fixtures" || fail=1
phase core cli-contract python3 tests/providers/contract.py "$bin" || fail=1
phase core pi-lifetime python3 tests/providers/pi_lifetime.py "$bin" || fail=1
phase core retry python3 tests/providers/retry.py "$bin" || fail=1
phase core objectives python3 tests/providers/objectives.py "$bin" || fail=1
phase core claude-wait python3 tests/providers/claude_wait.py "$bin" || fail=1
phase core reporting python3 tests/providers/reporting.py "$bin" || fail=1
phase core acp python3 tests/providers/acp.py "$bin" || fail=1
phase core agy-scratch python3 tests/providers/agy_scratch.py "$bin" || fail=1
phase core agy-lifetime python3 tests/providers/agy_lifetime.py "$bin" || fail=1
phase core expiry python3 tests/providers/expiry.py "$bin" || fail=1
phase core interrupted python3 tests/providers/interrupted.py "$bin" || fail=1
phase core children python3 tests/providers/children.py "$bin" || fail=1
phase core resume python3 tests/providers/restart.py "$bin" || fail=1
phase core threads python3 tests/providers/threads.py "$bin" || fail=1
phase core park python3 tests/providers/park.py "$bin" || fail=1
phase core gateway python3 tests/providers/gateway.py "$bin" || fail=1
phase core windows python3 tests/providers/windows.py "$bin" || fail=1
phase core prompts python3 tests/providers/prompts.py "$bin" || fail=1
phase core side python3 tests/providers/side.py "$bin" || fail=1
phase core source python3 tests/providers/source.py "$bin" || fail=1
phase core environment python3 tests/providers/environment.py "$bin" || fail=1
phase core handback python3 tests/handback.py "$bin" || fail=1
phase core restart-request python3 tests/restart_request.py "$bin" || fail=1
phase core afterwatch python3 tests/afterwatch/run.py "$bin" || fail=1
phase admission isolation python3 tests/isolation/run.py "$bin" || fail=1
phase admission health python3 tests/health.py "$bin" || fail=1
phase admission pressure python3 tests/pressure.py "$bin" || fail=1
phase admission reserved python3 tests/reserved.py "$bin" || fail=1
phase admission cutoff python3 tests/cutoff.py "$bin" || fail=1
phase admission drain-cap python3 tests/drain_cap.py "$bin" || fail=1
phase admission silent-update python3 tests/silent_update.py "$bin" || fail=1
phase admission harness-pair python3 tests/harness_pair.py "$bin" || fail=1
phase admission lazy python3 tests/lazy.py "$bin" || fail=1
phase admission grants python3 tests/grants.py "$bin" || fail=1
phase admission claim-fairness python3 tests/claim_fairness.py "$bin" || fail=1
phase admission atomic-place python3 tests/atomic_place.py "$bin" || fail=1
phase admission turn-users python3 tests/turn_users.py "$bin" || fail=1
phase admission turn-limits python3 tests/turn_limits.py "$bin" || fail=1
phase admission cold python3 tests/cold.py "$bin" || fail=1
phase admission catalog python3 tests/catalog.py "$bin" || fail=1
phase admission page python3 tests/page.py "$bin" || fail=1
phase admission relationship python3 tests/relationship.py "$bin" || fail=1
for case in fast slow refusal stop expired regrant; do
    phase admission "preparation-$case" python3 tests/lifecycle/grace.py "$bin" "$case" || fail=1
done
phase admission capacity python3 tests/providers/capacity.py "$bin" || fail=1
phase core turn python3 tests/turn/check.py "$bin" "$ref/runner-rs/src/testdata" || fail=1
phase storage worktrees python3 tests/worktrees/run.py "$bin" || fail=1
phase storage interrupted-add python3 tests/worktrees/interrupted_add.py "$bin" || fail=1
phase storage freshness python3 tests/worktrees/freshness.py "$bin" || fail=1
phase storage history python3 tests/worktrees/history.py "$bin" || fail=1
phase storage copy-retry python3 tests/worktrees/copy_retry.py "$bin" || fail=1
phase storage copy-overlap python3 tests/worktrees/copy_overlap.py "$bin" || fail=1
phase storage standing python3 tests/worktrees/standing.py "$bin" || fail=1
phase storage standing-migration python3 tests/worktrees/standing_migration.py "$bin" || fail=1
phase storage repositories python3 tests/repositories/run.py "$bin" || fail=1
phase services accounts bash tests/accounts/run.sh "$bin" || fail=1
phase services material python3 tests/material/check.py "$bin" || fail=1
phase services roots python3 tests/material/roots.py "$bin" || fail=1
phase admission integration python3 tests/integration.py "$bin" || fail=1
phase admission negotiation python3 tests/negotiation.py "$bin" || fail=1
phase admission offers python3 tests/capabilities.py "$bin" "$ref" || fail=1
phase admission lane-matrix python3 tests/lane_matrix.py "$bin" "$ref" || fail=1
phase services services bash tests/services/run.sh "$bin" "$ref" || fail=1
phase services flight python3 tests/flight/check.py "$bin" || fail=1
phase services matcher python3 tests/flight/matcher.py "$bin" || fail=1
phase services diagnostics python3 tests/flight/diagnostics.py "$bin" || fail=1
phase services capture python3 tests/flight/stream.py "$bin" || fail=1
phase services integrations python3 tests/integrations/check.py "$bin" || fail=1
phase services launch python3 tests/integrations/launch.py "$bin" || fail=1
phase services cdp python3 tests/integrations/cdp.py "$bin" || fail=1
phase services page-files python3 tests/integrations/page_files.py "$bin" || fail=1
phase admission scenarios python3 tests/scenarios.py "$bin" || fail=1
phase storage restart python3 tests/restart.py "$bin" || fail=1
phase storage outage python3 tests/outage.py "$bin" || fail=1
phase storage pending python3 tests/pending.py "$bin" || fail=1
phase services state python3 tests/state/run.py "$bin" "$ref" || fail=1
phase services voice python3 tests/voice/check.py "$bin" || fail=1
phase admission voice-hints python3 tests/voice/hints.py "$bin" || fail=1
phase storage disk python3 tests/disk/run.py "$bin" || fail=1
phase storage disk-walk python3 tests/disk/walk.py "$bin" || fail=1
phase storage disk-scratch python3 tests/disk/scratch.py "$bin" || fail=1
# Validate deterministic event counts without mixing diagnostic timing with Rattle results.
phase core pacing-sanity bash tests/delivery/run.sh "$bin" sim >/dev/null || fail=1
exit "$fail"
