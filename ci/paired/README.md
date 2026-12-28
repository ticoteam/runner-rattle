# Paired study driver

The source and tests stay at 28ceb1fbf56ce0d7c81d02e3a0d8809264ecbe9f. The
driver comes from its own reviewed commit under `driver/ci`. The action
does not select a runner, trigger a workflow or save an action cache.

A pair occupies one disposable Linux x86-64 worker. The parent job supplies
the pinned application at the workspace root, the driver at the job SHA in
`driver`, the matching toolchain and immutable reference at `toolchain` and
`reference`, and the verified launcher on PATH. The driver requires the same
fixed-point compiler as A1. Record checkout, compiler restore, swap and
launcher setup separately. Use one pair per worker with STUDY_ROUND from
1 to 5 and APP_REVISION equal to the application commit. The action runs
once with CACHE_STATE cold and again with CACHE_STATE warm in the same job.
A failed cold leg invalidates its own warm leg only.

Both legs use three Bazel jobs. Debug, proof and optimized action stores
are separate. Within each executable mode the first build, no-op and
one-line behavior edit use the same command and private writable cache.
Each edit prints a distinct marker that encodes the pair, leg and mode.
It must change both the source ID and executable digest. Both original
executables run the full functional suite before editing. Both proof
targets and forced unit execution remain enabled.

The cold leg records the cache entries before each edit, then verifies and
moves only those entries to the warm directory. The timed transfer
includes content verification. Its manifest and warm checkout timings
are separate from build times. The warm leg starts with a fresh worktree
and Bazel output tree. It checks each original executable's source ID,
release output, size and digest against the cold result, then checks the
no-op again. Each phase publishes the cumulative measurement directory
and pressure observations. Never add together overlapping checkpoints.
Use the last successful checkpoint per leg and preserve failures.

Both legs share a kernel, page cache, compiler and launcher. The repository
download cache moves locally. This is a same-worker transfer measurement.
It cannot estimate cache service latency or cold-start effects on a second
VM. The A1 study used a different method and remains a separate series.
