#!/usr/bin/env bash
# Fetch the pinned launcher only on a disposable public x64 worker.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "$(uname -sm)" = "Linux x86_64"
grep -qw avx2 /proc/cpuinfo
python3 ci/stamp.py
curl --fail --location --silent --show-error --retry 3 \
    https://github.com/bazelbuild/bazelisk/releases/download/v1.31.0/bazelisk-linux-amd64 \
    -o "$RUNNER_TEMP/bazel"
echo "37c6c243a5a0d2cb6a16a74012c108c47ae9eb5c0455251881e66e7f393a4ce1  $RUNNER_TEMP/bazel" | sha256sum --check --status
chmod +x "$RUNNER_TEMP/bazel"
echo "$RUNNER_TEMP" >> "$GITHUB_PATH"
"$RUNNER_TEMP/bazel" --batch version
