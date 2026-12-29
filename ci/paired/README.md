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

### First transfer observation

[Pair 3](https://github.com/ticoteam/runner-rattle/actions/runs/52389152318/job/162048979515)
published the cold transfer and warm debug checkpoints. Verifying and
moving the seed took 89.410 s. Creating the new source checkout took
0.059 s. The warm leg required an absent output tree. Its fetch explicitly
selected the repository cache moved to `warm/repo`. Fetch exited zero
in 43.991 s cold and 8.875 s warm. The original debug builds took
1,099.631 and 5.995 s. Both originals and no-ops gave `dev`, source ID
`a9d4b85e197c50db` and a 5,542,032-byte executable with SHA-256
`1ac8e64aae9905c511010e3b01a6351616fae9645a5f8b6de6569db8dff6a890`.

This single checkpoint comparison establishes the selected path and
matching binaries. The fetch could still access the network. It does
not report which repository downloads hit the cache. The separate
action counts in Bazel summaries cannot answer that question.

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

The [first replacement for pair 5](https://github.com/ticoteam/runner-rattle/actions/runs/52398118923/job/162079373225)
also lost communication before the debug checkpoint at 23:13:38 UTC,
3,119 seconds after starting. The [second replacement](https://github.com/ticoteam/runner-rattle/actions/runs/52406351876/job/162107205276)
uses f5293e4. Only the recovery workflow's display name and matrix
changed. It selects pair 5 alone and verifies the same driver blobs.

In the trusted reporting job after all three runs finish, use
`python3 ci/pair_report.py --recovery 52398118923 --second-recovery 52406351876`.
The second option requires the first. The reader selects original jobs
1, 3 and 4, pair 2 from the first recovery and pair 5 from the second.
With only the first option, pair 5 still points to its failed first
replacement. With no options, the reader selects the original jobs.
Either incomplete selection writes the available evidence to
`paired-results.json` and fails the five-pair check.

`original_losses` records the initial two failures. When the first
recovery is selected, `recovery_losses` records its failed pair 5.
Each row includes its own trigger interval, duration, available billing
and immediate replacement job ID if selected. The reader refuses to
replace a successful job. Failed times stay outside matched build times.
