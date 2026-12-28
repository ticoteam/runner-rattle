#!/usr/bin/env bash
# Each sample gets an independent process for per-child CPU and peak RSS.
set -euo pipefail
binary=${1:?expected runner binary}
case "${2:-sim}" in
    sim|wall) modes=("${2:-sim}");;
    both) modes=(sim wall);;
    *) echo 'expected sim, wall or both' >&2; exit 2;;
esac
base=$(dirname "$0")
python3 "$base/measure.py" "$binary" startup
for mode in "${modes[@]}"; do
    for turns in 1 10 30; do
        for policy in adaptive fixed; do
            python3 "$base/measure.py" "$binary" "$mode" "$turns" "$policy"
        done
    done
done
