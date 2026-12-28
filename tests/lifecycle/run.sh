#!/usr/bin/env bash
set -euo pipefail
: "${1:?runner binary}" "${2:?pinned Tico source root}"
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
python3 "$(dirname "$0")/cases.py" "$1" "$temp"
python3 "$(dirname "$0")/loopback.py" "$1"
python3 "$(dirname "$0")/stalled.py" "$1"
python3 "$(dirname "$0")/stalled.py" "$1" prepare
python3 "$(dirname "$0")/retiring.py" "$1"
python3 "$(dirname "$0")/replaced.py" "$1"
python3 "$(dirname "$0")/tool.py" "$1"
python3 "$(dirname "$0")/events.py" "$1"
npm install --prefix "$temp" --no-audit --no-fund --no-save --loglevel=error everystate@0.4.3
python3 "$(dirname "$0")/formal.py" "$temp/node_modules/.bin/everystate" "$2/formal" "$temp"
