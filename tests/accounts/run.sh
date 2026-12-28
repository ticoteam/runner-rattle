#!/usr/bin/env bash
set -euo pipefail
python3 "$(dirname "$0")/cases.py" "${1:?runner binary}"
