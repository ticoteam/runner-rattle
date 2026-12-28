#!/usr/bin/env bash
# Use the pinned upstream functions without modifying the compiler source.
set -euo pipefail
cd toolchain/rattle
test "$(git rev-parse HEAD)" = "$RATTLE"
source bootstrap/steps.sh
export JOBS=3 ANTT_CACHE_DIR=$PWD/build/stage1/antt-cache
mkdir -p build/stage{1..5}
stamp() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$1"; }
stamp "$1"
case "$1" in
  reference)
    if ! test -e build/ready; then
      (cd ../antt && rustup target add x86_64-unknown-linux-musl && rustc -Vv)
      stamp stage0
      build_antt
      generate_sources
      bootstrap/mounts/generate.sh
      rm -rf build/cargo/{x86_64-unknown-linux-musl,release/{deps,build,.fingerprint}}
      touch build/ready
    fi
    stamp stage1
    compile_with_antt build/stage1/bootstrap
    test -x build/stage1/bootstrap
    rm -rf build/stage1/{antt-cache,bootstrap.work} build/cargo
    ;;
  prover)
    (cd ../antt && rustup target add x86_64-unknown-linux-musl && cargo fetch --locked --target x86_64-unknown-linux-musl)
    stamp stage2
    compile_with_prover build/stage1/bootstrap build/stage2
    build_image
    link build/stage1/bootstrap build/stage2 rattle --image "$image"
    mv "$image" build/image
    rm -rf build/cargo build/stage1
    ;;
  dev)
    stamp stage3
    optimize build/stage2/rattle build/stage3
    link build/stage2/rattle build/stage3 rattle --image build/image
    rm -rf build/stage2
    ;;
  fixedpoint)
    for n in 4 5; do
      stamp "stage$n"
      prior=build/stage$((n-1))/rattle
      optimize "$prior" "build/stage$n" -O3 --profile compiler/cli/rattle/profile.txt
      link "$prior" "build/stage$n" rattle --image build/image
    done
    diff --recursive --brief build/stage4 build/stage5
    cp build/stage5/rattle build/rattle
    sha256sum build/rattle
    rm -rf build/stage{1..5} build/image build/compiler build/mounts build/call-table build/x86-model
    ;;
  *) exit 2 ;;
esac
stamp complete
du -sh build
