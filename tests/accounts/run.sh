#!/usr/bin/env bash
set -euo pipefail
failed=0
python3 ci/resources.py accounts-cases python3 "$(dirname "$0")/cases.py" "${1:?runner binary}" || failed=1
python3 ci/resources.py accounts-size python3 "$(dirname "$0")/size.py" "$1" || failed=1
python3 ci/resources.py accounts-device python3 "$(dirname "$0")/device.py" "$1" || failed=1
python3 ci/resources.py accounts-rejected python3 "$(dirname "$0")/rejected.py" "$1" || failed=1
python3 ci/resources.py accounts-marks python3 "$(dirname "$0")/marks.py" "$1" || failed=1
python3 ci/resources.py accounts-windows python3 "$(dirname "$0")/windows.py" "$1" || failed=1
python3 ci/resources.py accounts-credits python3 "$(dirname "$0")/credits.py" "$1" || failed=1
python3 ci/resources.py accounts-usage-http python3 "$(dirname "$0")/usage_http.py" "$1" || failed=1
python3 ci/resources.py accounts-agy python3 "$(dirname "$0")/agy.py" "$1" || failed=1
python3 ci/resources.py accounts-after-usage python3 "$(dirname "$0")/after_usage.py" "$1" || failed=1
python3 ci/resources.py accounts-receipts python3 "$(dirname "$0")/receipts.py" "$1" || failed=1
python3 ci/resources.py accounts-progress python3 "$(dirname "$0")/progress.py" "$1" || failed=1
python3 ci/resources.py accounts-offers python3 "$(dirname "$0")/offers.py" "$1" || failed=1
python3 ci/resources.py accounts-unlist python3 "$(dirname "$0")/unlist.py" "$1" || failed=1
python3 ci/resources.py accounts-activation python3 "$(dirname "$0")/activation.py" "$1" || failed=1
python3 ci/resources.py accounts-switch python3 "$(dirname "$0")/switch.py" "$1" || failed=1
python3 ci/resources.py accounts-attempts python3 "$(dirname "$0")/attempts.py" "$1" || failed=1
python3 ci/resources.py accounts-payer python3 "$(dirname "$0")/payer.py" "$1" || failed=1
python3 ci/resources.py accounts-slots python3 "$(dirname "$0")/slots.py" "$1" || failed=1
python3 ci/resources.py accounts-kept-codex python3 "$(dirname "$0")/kept_codex.py" "$1" || failed=1
python3 ci/resources.py accounts-connect python3 "$(dirname "$0")/connect.py" "$1" || failed=1
python3 ci/resources.py accounts-profile python3 "$(dirname "$0")/profile.py" "$1" || failed=1
python3 ci/resources.py accounts-named python3 "$(dirname "$0")/named.py" "$1" || failed=1
python3 ci/resources.py accounts-live-profiles python3 "$(dirname "$0")/live_profiles.py" "$1" || failed=1
exit "$failed"
