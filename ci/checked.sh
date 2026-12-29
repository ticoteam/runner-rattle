#!/usr/bin/env bash
set -euo pipefail
flags=(--jobs=3 --sandbox_default_allow_network=false "--disk_cache=$RUNNER_TEMP/stdlib-actions")
export MEASURE_FLAVOR=checked
case "${1:?phase}" in
    prepare)
        sha256sum toolchain/rattle/build/rattle
        grep MemTotal /proc/meminfo
        nproc
        sudo fallocate -l 16G /swap-rattle
        sudo chmod 600 /swap-rattle
        sudo mkswap /swap-rattle
        sudo swapon /swap-rattle
        python3 ci/resources.py compile-reaper bash ci/reaper.sh
        python3 ci/resources.py fetch bazel --batch fetch //:runner_test //:optimized
        ;;
    std)
        python3 ci/resources.py standard-library bazel --batch build "${flags[@]}" @rattle//library/std:std
        ;;
    proofs)
        python3 ci/resources.py proofs bazel --batch build "${flags[@]}" //:runner.tests
        ;;
    debug)
        python3 ci/resources.py debug bazel --batch build "${flags[@]}" //:runner
        ;;
    unit)
        python3 ci/resources.py unit bazel --batch test "${flags[@]}" --test_output=errors //:runner_test
        ;;
    optimized)
        export MEASURE_FLAVOR=optimized
        python3 ci/resources.py optimized bazel --batch build "${flags[@]}" //:optimized
        ;;
    suite)
        python3 ci/resources.py suite bash ci/test.sh bazel-bin/runner "$PWD/reference"
        ;;
    optimized-suite)
        export MEASURE_FLAVOR=optimized
        python3 ci/resources.py suite bash ci/test.sh bazel-bin/runner.optimized "$PWD/reference"
        ;;
    *) exit 2 ;;
esac
