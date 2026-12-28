#!/usr/bin/env bash
set -euo pipefail
python3 "$(dirname "$0")/cases.py" "${1:?runner binary}"
python3 "$(dirname "$0")/children.py" "$1"
python3 "$(dirname "$0")/optional.py" "$1"
python3 "$(dirname "$0")/browser_exit.py" "$1"
python3 "$(dirname "$0")/model_exit.py" "$1"
python3 "$(dirname "$0")/placement.py" "$1"
python3 "$(dirname "$0")/preservation.py" "$1"
python3 "$(dirname "$0")/artifacts.py" "$1"
python3 "$(dirname "$0")/rooms.py" "$1"
python3 "$(dirname "$0")/runtime.py" "$1"
python3 "$(dirname "$0")/harness.py" "$1"
python3 "$(dirname "$0")/harness_turn.py" "$1"
