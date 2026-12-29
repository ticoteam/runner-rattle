#!/usr/bin/env bash
set -euo pipefail
failed=0
: "${1:?runner binary}" "${2:?pinned Tico source root}"
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
python3 ci/resources.py lifecycle-cases python3 "$(dirname "$0")/cases.py" "$1" "$temp" || failed=1
python3 ci/resources.py lifecycle-loopback python3 "$(dirname "$0")/loopback.py" "$1" || failed=1
python3 ci/resources.py lifecycle-launch python3 "$(dirname "$0")/launch.py" "$1" "$2" || failed=1
python3 ci/resources.py lifecycle-stalled python3 "$(dirname "$0")/stalled.py" "$1" || failed=1
python3 ci/resources.py lifecycle-stalled-prepare python3 "$(dirname "$0")/stalled.py" "$1" prepare || failed=1
python3 ci/resources.py lifecycle-retiring python3 "$(dirname "$0")/retiring.py" "$1" || failed=1
python3 ci/resources.py lifecycle-claude-race python3 "$(dirname "$0")/claude_race.py" "$1" || failed=1
python3 ci/resources.py lifecycle-handoff python3 "$(dirname "$0")/handoff.py" "$1" || failed=1
python3 ci/resources.py lifecycle-reap-wait python3 "$(dirname "$0")/reap_wait.py" "$1" || failed=1
python3 ci/resources.py lifecycle-replaced python3 "$(dirname "$0")/replaced.py" "$1" || failed=1
python3 ci/resources.py lifecycle-tool python3 "$(dirname "$0")/tool.py" "$1" || failed=1
python3 ci/resources.py lifecycle-events python3 "$(dirname "$0")/events.py" "$1" || failed=1
npm install --prefix "$temp" --no-audit --no-fund --no-save --loglevel=error everystate@0.4.3
python3 ci/resources.py lifecycle-formal python3 "$(dirname "$0")/formal.py" "$temp/node_modules/.bin/everystate" "$2/formal" "$temp" || failed=1
exit "$failed"
