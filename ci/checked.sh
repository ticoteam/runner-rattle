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
export MEASURE_FLAVOR=checked
python3 ci/resources.py compile-reaper bash ci/reaper.sh
python3 ci/resources.py fetch bazel --batch fetch //:runner_test //:optimized
python3 ci/resources.py proofs bazel --batch build "${flags[@]}" //:runner.tests
python3 ci/resources.py debug bazel --batch build "${flags[@]}" //:runner
python3 ci/resources.py unit bazel --batch test "${flags[@]}" --test_output=errors //:runner_test
python3 ci/resources.py suite bash ci/test.sh bazel-bin/runner "$PWD/reference"
export MEASURE_FLAVOR=optimized
python3 ci/resources.py optimized bazel --batch build "${flags[@]}" //:optimized
python3 ci/resources.py suite bash ci/test.sh bazel-bin/runner.optimized "$PWD/reference"
