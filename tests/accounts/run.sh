#!/usr/bin/env bash
set -euo pipefail
python3 "$(dirname "$0")/cases.py" "${1:?runner binary}"
python3 "$(dirname "$0")/size.py" "$1"
python3 "$(dirname "$0")/rejected.py" "$1"
python3 "$(dirname "$0")/marks.py" "$1"
python3 "$(dirname "$0")/windows.py" "$1"
python3 "$(dirname "$0")/receipts.py" "$1"
python3 "$(dirname "$0")/progress.py" "$1"
python3 "$(dirname "$0")/offers.py" "$1"
python3 "$(dirname "$0")/unlist.py" "$1"
python3 "$(dirname "$0")/activation.py" "$1"
python3 "$(dirname "$0")/switch.py" "$1"
python3 "$(dirname "$0")/attempts.py" "$1"
