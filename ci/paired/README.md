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

The [candidate study](https://github.com/ticoteam/runner-rattle/actions/runs/52389152318)
uses driver fa97879 and the frozen application above. The
[report reader](../pair_report.py) checks five job identities, source and
binary evidence, command exits and actual warm disk hits. It retains
complete pairs even if another pair fails and requires all five for
aggregate figures. An attempt 2 would require separate review.

Each stage has a pressure file. The watcher samples every 15 seconds.
Report the highest observed compiler count and single compiler RSS,
maximum swap in use and minimum available memory. Subtract host OOM and
full memory stall counters only across the observed interval. It ends
before the final command exit. A single snapshot cannot establish a
counter change. An absent compiler sample cannot establish peak RSS.
Keep unavailable samples and malformed pressure data visible separately
from measured command failures. Host-wide changes cannot establish why
a runner disconnected.

## Recovery selection

At 22:19:20 UTC on 2026-12-28 GitHub reported lost communication with
[pair 2](https://github.com/ticoteam/runner-rattle/actions/runs/52389152318/job/162048979872)
after 3,120 seconds and
[pair 5](https://github.com/ticoteam/runner-rattle/actions/runs/52389152318/job/162048979865)
after 3,121 seconds. Neither had a debug checkpoint. No observation identifies
the command that was executing when contact was lost.

The [separate recovery](https://github.com/ticoteam/runner-rattle/actions/runs/52398118923)
uses trigger 0a1af11 and the same pinned 28ceb1f application. The workflow
checks the Git blob IDs of pair.py, the composite action, resources.py,
stamp.py and watch_unit.py against fa97879 before measurement.
The report expects each run's actual SHA in the resource records.
It identifies both replacement jobs by ID and accepts only complete pairs
with successful command exits. A cold leg from one run can never seed a
reported warm leg from the other.

In the trusted reporting job, after both attempts finish, use
`python3 ci/pair_report.py --recovery 52398118923`. Without that option
the report selects only the original jobs, writes the incomplete data to
`paired-results.json` and fails the five-pair check. The loss ledger keeps
both failed jobs' times and any available billing records separate. For
a replacement, the trigger interval starts with the recovery run.
