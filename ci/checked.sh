#!/usr/bin/env bash
set -euo pipefail
sha256sum toolchain/rattle/build/rattle
grep MemTotal /proc/meminfo
nproc
sudo fallocate -l 16G /swap-rattle
sudo chmod 600 /swap-rattle
sudo mkswap /swap-rattle
sudo swapon /swap-rattle
flags=(--jobs=3 --sandbox_default_allow_network=false)
bazel build "${flags[@]}" //:runner
bazel test "${flags[@]}" --test_output=errors //:runner_test
bash ci/test.sh bazel-bin/runner "$PWD/reference"
bazel build "${flags[@]}" //:optimized
bash ci/test.sh bazel-bin/optimized "$PWD/reference"
