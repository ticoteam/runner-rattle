#!/usr/bin/env bash
# Diagnostic only. Exercises the shared Rust syntax subset while AnTT bootstraps.
# Always run the original .rt inputs separately in the checked workflow.
set -euo pipefail
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
for f in $(find src -name '*.rt' -type f); do
    target="$out/${f%.rt}.rs"
    mkdir -p "$(dirname "$target")"
    sed -E '/^#!\[(dialect|targets)\(/d; /^#\[total\]/d; /^[[:space:]]+(requires|ensures) .*[{].*[}][[:space:]]*$/d; /^[[:space:]]+(pub )?ghost .*[{].*[}],[[:space:]]*$/d' "$f" > "$target"
done
rustc --version
TICO_BUILD_ID=$(python3 ci/stamp.py)
export TICO_BUILD_ID
flags=(--edition=2024 --remap-path-prefix="$out=diagnostic" -A dead_code)
export MEASURE_FLAVOR=diagnostic
python3 ci/resources.py compile-reaper bash ci/reaper.sh
if [[ ${DIALECT_LANE:-all} == wire ]]; then
    test "$(git -C reference rev-parse HEAD)" = c4cf6bd11319fd042c6d2156ad8bdc991ba35327
    python3 ci/resources.py compile-wire rustc "${flags[@]}" "$out/src/main.rs" -o "$out/runner"
    failed=0
    python3 ci/resources.py wire /usr/bin/python3 tests/wire.py "$out/runner" "$PWD/reference" || failed=1
    python3 ci/resources.py disk-traffic /usr/bin/python3 tests/disk/traffic.py "$out/runner" "$PWD/reference" || failed=1
    for size in 1 10 30; do
        python3 ci/resources.py "overlap-$size" python3 ci/overlap.py "$out/runner" "$size" 1 || failed=1
    done
    exit "$failed"
fi
failed=0
if [[ ${DIALECT_LANE:-all} == core || ${DIALECT_LANE:-all} == all ]]; then
    python3 ci/resources.py compile-unit rustc "${flags[@]}" --test "$out/src/main.rs" -o "$out/unit"
    python3 ci/resources.py unit "$out/unit" --test-threads=1 || failed=1
fi
python3 ci/resources.py compile rustc "${flags[@]}" "$out/src/main.rs" -o "$out/runner"
if [[ ${DIALECT_LANE:-all} == lock-control ]]; then
    # Only used on the separately checked-out pre-fix sources. Retain the
    # command's failing exit code. No other assertion is the target failure.
    if python3 ci/resources.py pre-fix-copy python3 tests/worktrees/copy_overlap.py "$out/runner" 2>&1 | tee "$out/control.log"; then
        echo "The pre-fix runner did not reproduce duplicate starts"
        exit 1
    fi
    grep -F 'copy lock held at timeout' "$out/control.log"
    grep -E "AssertionError: .*stalled copy starts.*slow[0-8]': [2-9]" "$out/control.log"
    exit 0
fi
python3 ci/resources.py suite bash ci/test.sh "$out/runner" "$PWD/reference" || failed=1
if [[ ${PACE_CONTROL:-false} == true && ${DIALECT_LANE:-all} == core ]]; then
    for size in 1 10 30 0; do
        python3 ci/resources.py "elapsed-$size" python3 ci/paced.py "$out/runner" "$size" adaptive 1 || failed=1
    done
fi
exit "$failed"
