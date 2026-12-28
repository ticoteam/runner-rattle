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
    exit 0
fi
case "$CACHE_STATE" in
    rattle-v1-x64-"$RATTLE"-reference)
        tool="$base/build/stage1/bootstrap"
        interfaces="$base/build/frontend"
        mkdir -p "$interfaces"
        python3 ci/resources.py interfaces bash ci/frontend.sh library
        ;;
    rattle-v1-x64-"$RATTLE"-prover)
        tool="$base/build/stage2/rattle"
        interfaces="$base/build/stage2"
        ;;
    *) echo "unexpected stage cache" >&2; exit 1 ;;
esac
sha256sum "$tool"
args=(--crate-name runner --env "runner/TICO_BUILD_ID=$(python3 ci/stamp.py)" --tests --threads 1)
for crate in core std; do
    args+=(--interface "$interfaces/$crate.interface" --codegen-interface "$interfaces/$crate.codegen-interface")
done
python3 ci/resources.py runner-interface "$tool" interface "${args[@]}" --output runner.rti src/main.rt
python3 ci/resources.py runner-bodies "$tool" bodies "${args[@]}" --output runner.rtb src/main.rt
