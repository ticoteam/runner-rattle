#!/usr/bin/env bash
# Early source diagnostics. No link, no proof waiver and no baseline timing.
set -euo pipefail
base=$PWD/toolchain/rattle
test "$(git -C "$base" rev-parse HEAD)" = "$RATTLE"
if [[ ${1:-} == library ]]; then
    cd "$base"
    source bootstrap/steps.sh
    for crate in $(crates library/std); do
        echo "Preparing $crate"
        source_step build/stage1/bootstrap build/frontend "$crate" interface
        source_step build/stage1/bootstrap build/frontend "$crate" codegen-interface
    done
    touch build/frontend/ready
    exit 0
fi
case "$CACHE_STATE" in
    rattle-v1-x64-"$RATTLE"-reference)
        tool="$base/build/stage1/bootstrap"
        interfaces="$base/build/frontend"
        test -f "$interfaces/ready"
        ;;
    rattle-v1-x64-"$RATTLE"-prover)
        tool="$base/build/stage2/rattle"
        interfaces="$base/build/stage2"
        ;;
    *) echo "unexpected stage cache" >&2; exit 1 ;;
esac
sha256sum "$tool"
args=(--crate-name runner --env "runner/TICO_BUILD_ID=$(python3 ci/stamp.py)" --threads 1)
for crate in core std; do
    args+=(--interface "$interfaces/$crate.interface" --codegen-interface "$interfaces/$crate.codegen-interface")
done
python3 ci/resources.py runner-interface "$tool" interface "${args[@]}" --tests --output runner.rti src/main.rt
test -s runner.rti
if [[ $CACHE_STATE == *-reference ]]; then
    # Stage 1 has neither the optimizer's bodies step nor a prover.
    python3 ci/resources.py runner-object "$tool" object --baseline "${args[@]}" --tests --output runner-tests.rto src/main.rt
    python3 ci/resources.py runner-application "$tool" object --baseline "${args[@]}" --output runner.rto src/main.rt
    test -s runner-tests.rto && test -s runner.rto || exit 1
    wc -c runner.rti runner-tests.rto runner.rto
    sha256sum runner.rti runner-tests.rto runner.rto
else
    python3 ci/resources.py runner-bodies "$tool" bodies "${args[@]}" --tests --output runner.rtb src/main.rt
    test -s runner.rtb
    wc -c runner.rti runner.rtb
fi
