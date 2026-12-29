#!/usr/bin/env bash
# Every sample has an independent child for separate CPU and RSS accounting.
set -euo pipefail
binary=${1:?expected runner binary}
case "${2:-sim}" in
    sim|wall) modes=("${2:-sim}");;
    both) modes=(sim wall);;
    *) echo 'expected sim, wall or both' >&2; exit 2;;
esac
rounds=${3:-1}
[[ "$rounds" =~ ^[1-9][0-9]*$ ]] || exit 2
base=$(dirname "$0")
samples=$(mktemp)
trap 'rm -f "$samples"' EXIT
for ((round=1; round<=rounds; round++)); do
    export DELIVERY_ROUND="$round"
    python3 "$base/measure.py" "$binary" startup | tee -a "$samples"
    for mode in "${modes[@]}"; do
        order=$round
        for turns in 1 10 30; do
            policies=(adaptive fixed)
            if ((order % 2 == 0)); then policies=(fixed adaptive); fi
            for policy in "${policies[@]}"; do
                python3 "$base/measure.py" "$binary" "$mode" "$turns" "$policy" | tee -a "$samples"
            done
            order=$((order + 1))
        done
    done
done
if ((rounds > 1)); then
    python3 "$base/summary.py" "$samples" "$rounds"
fi
