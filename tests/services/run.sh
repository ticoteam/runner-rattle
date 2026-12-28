#!/usr/bin/env bash
set -euo pipefail
failed=0
python3 ci/resources.py services-trust python3 "$(dirname "$0")/trust.py" "$1" || failed=1
python3 ci/resources.py services-versions python3 "$(dirname "$0")/versions.py" "$1" || failed=1
python3 ci/resources.py services-mac_metrics python3 "$(dirname "$0")/mac_metrics.py" "$1" || failed=1
python3 ci/resources.py services-cases python3 "$(dirname "$0")/cases.py" "${1:?runner binary}" || failed=1
python3 ci/resources.py services-children python3 "$(dirname "$0")/children.py" "$1" || failed=1
python3 ci/resources.py services-optional python3 "$(dirname "$0")/optional.py" "$1" || failed=1
python3 ci/resources.py services-profile-process python3 "$(dirname "$0")/profile_process.py" "$1" || failed=1
python3 ci/resources.py services-browser_exit python3 "$(dirname "$0")/browser_exit.py" "$1" || failed=1
python3 ci/resources.py services-model_exit python3 "$(dirname "$0")/model_exit.py" "$1" || failed=1
python3 ci/resources.py services-exit_turn python3 "$(dirname "$0")/exit_turn.py" "$1" || failed=1
python3 ci/resources.py services-inbox python3 "$(dirname "$0")/inbox.py" "$1" || failed=1
python3 ci/resources.py services-placement python3 "$(dirname "$0")/placement.py" "$1" || failed=1
python3 ci/resources.py services-repositories python3 "$(dirname "$0")/repositories.py" "$1" || failed=1
python3 ci/resources.py services-preservation python3 "$(dirname "$0")/preservation.py" "$1" || failed=1
python3 ci/resources.py services-artifacts python3 "$(dirname "$0")/artifacts.py" "$1" || failed=1
python3 ci/resources.py services-rooms python3 "$(dirname "$0")/rooms.py" "$1" || failed=1
python3 ci/resources.py services-runtime python3 "$(dirname "$0")/runtime.py" "$1" || failed=1
python3 ci/resources.py services-health python3 "$(dirname "$0")/health.py" "$1" || failed=1
python3 ci/resources.py services-harness python3 "$(dirname "$0")/harness.py" "$1" || failed=1
python3 ci/resources.py services-harness_turn python3 "$(dirname "$0")/harness_turn.py" "$1" || failed=1
python3 ci/resources.py services-catalog python3 "$(dirname "$0")/catalog.py" "$1" "${2:?pinned Tico checkout}" || failed=1
exit "$failed"
