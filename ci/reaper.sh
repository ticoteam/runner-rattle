#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_ACTIONS" = true
test "$(uname -sm)" = "Linux x86_64"
cc --version | head -1
cc -std=c11 -O2 -D_FORTIFY_SOURCE=3 -fstack-protector-strong -Wall -Wextra -Werror \
   "-DFIXTURE_PYTHON=\"$(python3 -c 'import sys; print(sys.executable)')\"" \
   child_reaper.c -o .fixture-reaper
stat --format='native reaper bytes %s' .fixture-reaper
