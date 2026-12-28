# Performance evidence

## Diagnostic cohort D1, December 28, 2026

**Single round on the shared Rust syntax only. No checked Rattle result.** Each row below is from [4f51ac1, Actions 52292370161](https://github.com/ticoteam/runner-rattle/actions/runs/52292370161), adaptive policy. Standard hosted Ubuntu 24.04 x64. The resources-diagnostics artifact preserves the raw timing and resource rows. The [delivery notes](delivery.md) describe the separate simulated and journal-with-modeled-transport lanes.

| Turns | Exact rows | Uploads | Polls | First p95 ms from generation / commit | Control p95 ms from generation / commit | Writer / poll handler p95 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 2,012 | 384 | 19 | 1.974 / 0.840 | 1.830 / 0.868 | 3.171 / 1.571 |
| 10 | 20,120 | 511 | 190 | 12.227 / 0.885 | 6.191 / 3.772 | 9.809 / 10.413 |
| 30 | 60,360 | 1,409 | 540 | 28.618 / 0.899 | 31.470 / 18.111 | 39.714 / 37.135 |

Ingress is after parsing and before acquiring the synthetic writer lock. Control excludes sequence 1, deltas and tokens. The two clocks begin at actual producer release and at local durability respectively. The producer uses one multiplexed thread. Simultaneous rows collected by a lane can share a transaction. A durable sync includes a journal write and SQLite mirror through the process adapter. The hub is an in-memory loopback HTTP server with a timed shared writer. Its equality checks compare every event, including payload, at rest and at ingress. This workload bypasses provider and scheduler startup.

| Turns | Wall s | CPU s runner / adapter / hub | Average cores summed | Reported RSS KiB runner / adapter / hub | SQLite calls |
| ---: | ---: | ---: | ---: | ---: | ---: |
| Idle | 60.077 | 0.063 / 0.112 / 0.085 | 0.0043 | 18,784 / 21,064 / 21,064 | 2 |
| 1 | 20.202 | 0.442 / 0.830 / 0.252 | 0.0754 | 19,312 / 21,052 / 22,332 | 2,669 |
| 10 | 20.665 | 2.763 / 5.896 / 0.441 | 0.4403 | 18,732 / 21,352 / 32,456 | 21,049 |
| 30 | 21.681 | 4.334 / 8.649 / 1.171 | 0.6528 | 18,592 / 21,492 / 55,496 | 30,972 |

Rusage snapshots cover three processes. The Python supervisor runs the fixed SQL statements and waits for the only child, the runner. The hub uses threads within the Python benchmark driver. Its snapshot includes initialization and excludes post-run equality checks. RSS is a high-water mark, which can include memory inherited at fork before exec. Adding the peaks would overstate concurrent memory.

| Turns | Outer wall s | User + system s | Average cores | Max process RSS KiB | FS blocks in / out | Switches voluntary / involuntary | Exit |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Idle | 60.523 | 0.202 + 0.075 | 0.0046 | 21,136 | 0 / 624 | 2,386 / 1 | 0 |
| 1 | 20.704 | 0.972 + 0.574 | 0.0747 | 23,612 | 0 / 79,136 | 24,435 / 2 | 0 |
| 10 | 20.789 | 6.082 + 3.062 | 0.4399 | 36,808 | 0 / 720,800 | 155,710 / 38 | 0 |
| 30 | 21.998 | 9.658 + 4.599 | 0.6481 | 66,608 | 0 / 1,142,216 | 190,106 / 123 | 0 |

Outer wait4 includes validation, waited children and shutdown. Each phase stands alone. Never add a parent measurement to nested observations. The 30-turn supervisor used 10.891 CPU seconds in the [previous diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52291358568) with a fresh SQLite connection per request. Connection reuse cut that observed number to 8.649 s, but scheduler load, batching and runner CPU changed too. This is a reason to investigate the bridge, insufficient evidence for a speedup claim.

## Checked cohort protocol

The trusted branch push that changes ci/study.baseline selects a frozen source revision. The study workflow requires a completed exact fixed-point compiler cache. It measures five cold workers with empty Bazel application caches and five warm workers seeded by the first unedited cold disk caches in the same run. Compiler construction is separate. Fresh input checkout, swap provisioning, Bazel launcher and compiler cache restoration are repeated. The proof target includes dependencies. The compiler fuses some checking with ordinary builds. A checked no-op and an executable behavior change from dev to dev-probe run after the debug build. A fingerprint and changed output prove the edit took effect. The edited variant never enters the shared disk cache. Tests rerun with result caching disabled.

An independent worker checks the optimized executable, records startup and runs five rounds of simulation, wall-clock modeled transport, loopback HTTP and idle. Fixed pacing is a measurement control only. The report uses within-round nearest-rank percentiles and the median and range over five rounds. Raw JSON retains resource counters, statuses, source and compiler fingerprints. The report rejects skipped jobs, diagnostic binaries, mixed revisions, duplicate rounds and failed phases. Failed workers keep their raw artifacts. The report itself runs before its own billing record is final. Job creation to start is the observed queue interval. Workflow creation to job completion approximates push to result and includes dependency waits. Unknown billed durations remain absent. No Rust baseline is pooled with the rewrite.

## D6 held-child memory, 2026-12-28

[23e35e3 diagnostic job](https://github.com/ticoteam/runner-rattle/actions/runs/52302766109/job/161753455905) on a four-core GitHub-hosted x86-64 Ubuntu 24.04 worker. One round at each size using the same runner source as 8c20ea7. [Raw counters](results/d6-overlap.jsonl) and [workload](../ci/overlap.py). Each cell below is the sum of RSS / PSS in KiB across the indicated role. RSS double counts shared pages. PSS apportions shared pages among mapping processes. The reapers are Python interpreters. The supervisor includes SQLite. The hub shares a process with the test driver.

| Concurrent fake Pi CLIs | Runner | CLIs | Reapers | Supervisor | Hub | Scan ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 5,732 / 3,944 | 12,040 / 5,774 | 11,068 / 4,832 | 21,576 / 11,400 | 22,232 / 12,078 | 1.73 |
| 10 | 5,900 / 4,097 | 119,324 / 53,475 | 110,752 / 43,557 | 23,428 / 12,884 | 22,320 / 11,764 | 6.65 |
| 30 | 6,192 / 4,376 | 358,328 / 156,542 | 332,136 / 126,515 | 27,336 / 16,645 | 22,380 / 11,673 | 16.58 |

The 30 reapers used 126,515 of 147,536 KiB of runner plus adapter PSS (85.8%). This is an implementation cost. Each holds an independent process group and adopts descendants for just one attempt. Preserve those protections when evaluating smaller helpers.

| Turns | Barrier s | Completion s | Outer wall s | User + system s | Average cores | Max single RSS KiB | Input / output blocks | Voluntary / involuntary switches |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0.142 | 0.163 | 0.713 | 0.110 + 0.041 | 0.213 | 22,532 | 0 / 1,184 | 360 / 3 |
| 10 | 0.299 | 0.457 | 1.008 | 0.455 + 0.190 | 0.641 | 23,136 | 0 / 5,976 | 2,310 / 402 |
| 30 | 1.061 | 1.680 | 2.220 | 1.312 + 0.532 | 0.830 | 26,972 | 0 / 17,728 | 8,398 / 1,144 |

Capacity and turns_at_once equal the requested load. Distinct human-origin turns used normal admission and a reserved claim. Each received two explicit place checks, one unique start and one completed reply. Each fake CLI acknowledged its assigned session and waited for a shared release file. The process tree was checked before and after the smaps_rollup scan. Reads are sequential while all children are held. No child is counted by merely observing an HTTP request. Each turn sent one text delta. All five events per turn arrived in order and matched SQLite with final phase synced. Outer wall and process counters include startup, validation and teardown. This experiment is separate from the 2,000-delta workload and checked measurements.

## D7 and D8 Linux helper comparison

[Python control 43c8758](https://github.com/ticoteam/runner-rattle/actions/runs/52303162760/job/161754803428) and [native helper 5ff6103](https://github.com/ticoteam/runner-rattle/actions/runs/52303532959/job/161756066751) use the same runner sources and fixture workload. The external process helper changed. Both repeated the full eight-path wire check and the independent 1, 10 and 30 child barriers. [D7 counters](results/d7-overlap.jsonl) and [D8 counters](results/d8-overlap.jsonl) include per-role memory and outer process costs. The native helper was 17,272 bytes. Its separate compilation took 0.227 s wall, 0.098 s CPU and 28,708 KiB peak single-process RSS.

| Live CLIs | Python reapers RSS / PSS KiB | Native reapers RSS / PSS KiB | D8 runner RSS / PSS KiB | D8 supervisor RSS / PSS KiB | D8 CLI RSS KiB | D8 hub RSS KiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 11,044 / 4,830 | 1,664 / 141 | 5,756 / 3,968 | 20,996 / 11,136 | 11,936 | 22,172 |
| 10 | 110,824 / 43,553 | 16,672 / 1,206 | 6,028 / 4,226 | 22,968 / 12,723 | 119,476 | 22,252 |
| 30 | 331,916 / 126,514 | 50,004 / 3,238 | 6,340 / 4,525 | 26,884 / 16,477 | 358,356 | 22,388 |

At 30 simultaneous providers, runner plus supervisor and reapers fell from 147,677 to 24,240 KiB PSS (83.6% lower). CPU time in the outer process tree fell from 1.578 to 1.349 seconds. Outer wall time rose from 1.347 to 1.433 seconds. These are single observations on separate workers. Timing variation between D6 and D7 alone exceeds that wall difference. This comparison provides preliminary memory evidence only. Both helpers and the synthetic CLIs are outside the Rattle proof boundary.

## D13 elapsed loopback regression, 2026-12-28

**One diagnostic round, no Rattle timing claim.** [b827924](https://github.com/ticoteam/runner-rattle/actions/runs/52308040698/job/161771277675) repeated the synthetic HTTP and idle checks after the storage and lifecycle changes. Every active round matched exactly at rest and at the hub. The synthetic producer goes directly to the durable outbox. It bypasses the new provider text gathering interval. The [recorded summaries](results/d13-paced.jsonl) include the resource counters from both the three participating roles and the enclosing test process tree. Raw event observations are in the run artifact. The last column is the largest single-process RSS in the tree, including the measuring harness.

| Turns | Rows | Rows/s | Uploads/turn | First p95 ms emitted / committed | Control p95 ms emitted / committed | CPU seconds runner / adapter / hub | Outer CPU s | Peak KiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 2,012 | 100.1 | 386 | 1.781 / 0.633 | 1.961 / 0.776 | 0.531 / 0.779 / 0.351 | 1.683 | 23,564 |
| 10 | 20,120 | 998.1 | 51 | 1.595 / 0.563 | 4.324 / 3.663 | 2.314 / 4.360 / 0.462 | 7.180 | 36,852 |
| 30 | 60,360 | 2,967.9 | 47.77 | 18.938 / 0.624 | 19.381 / 8.678 | 4.156 / 8.749 / 1.267 | 14.278 | 66,688 |
| Idle | 0 | — | — | — | — | 0.094 / 0.151 / 0.087 | 0.349 | 21,016 |

At 30 turns the adapter used 8.75 CPU seconds in the 21.60-second measurement. It is a substantial implementation cost. The two latency origins measure different intervals and the percentiles cannot be subtracted to derive a storage percentile. The 60.08-second idle run saw six heartbeats and 31 claims.

## D21 diagnostic resource checkpoint

[cf5c45d on GitHub-hosted Ubuntu 24.04 x86-64](https://github.com/ticoteam/runner-rattle/actions/runs/52313159524) used four independent four-core workers. [All recorded phases](results/d21-checks.jsonl) include the exit-7 measurement control on each worker. This is one rustc diagnostic observation with erased proof clauses. The core worker compiled units before compiling the program. Its file cache differs from the admission and storage workers.

| Phase | Wall s | User s | System s | Mean cores | Max process KiB | Block I/O in / out | Switches voluntary / involuntary |
|---|---:|---:|---:|---:|---:|---:|---:|
| Core program compile | 3.729 | 5.084 | 0.365 | 1.461 | 473316 | 2200 / 49376 | 348 / 189 |
| Core tests | 130.943 | 10.917 | 3.768 | 0.112 | 113336 | 126184 / 145272 | 69131 / 491 |
| EveryState within core | 14.023 | 1.466 | 0.785 | 0.161 | 113336 | 125616 / 64712 | 9908 / 162 |
| Admission tests | 129.916 | 5.353 | 1.290 | 0.051 | 25832 | 560 / 18456 | 114766 / 245 |
| Storage tests | 156.417 | 14.135 | 7.262 | 0.137 | 40216 | 2128 / 143016 | 100520 / 877 |
| Wire tests | 34.409 | 2.153 | 0.362 | 0.073 | 30176 | 488 / 3632 | 35586 / 30 |
| 30-child barrier | 1.202 | 0.952 | 0.241 | 0.992 | 26632 | 0 / 16800 | 6841 / 1169 |

Linux wait4 reports cumulative CPU for the measured process and reaped descendants, including the synthetic hub and adapters where used. RSS is the highest single process peak. See the separate simultaneous memory samples above for full process groups. Nested phases overlap their parent and cannot be summed with it.

## D28 elapsed loopback regression, 2026-12-28

[4e3a61e on GitHub-hosted Ubuntu 24.04 x64](https://github.com/ticoteam/runner-rattle/actions/runs/52318104752/job/161805542299) repeated D13 with one real-time round per load. This is a rustc diagnostic observation. All 82,492 generated rows matched at rest and at the HTTP hub. The [numeric summaries](results/d28-paced.jsonl) include per-role measurements and the enclosing process tree, with raw latency arrays retained in the job artifact. Each row has one observation per turn for first text and ten per turn for controls. RSS is the peak for a single process, including the harness. The two CPU columns overlap.

| Turns | Rows | Rows/s | Uploads/turn | First p95 ms emitted / committed | Control p95 ms emitted / committed | CPU seconds runner / adapter / hub | Outer CPU s | Peak KiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 2,012 | 100.1 | 385 | 1.042 / 0.377 | 1.921 / 0.704 | 0.382 / 0.576 / 0.248 | 1.225 | 23,760 |
| 10 | 20,120 | 998.1 | 50.7 | 1.119 / 0.416 | 4.027 / 3.633 | 1.575 / 2.815 / 0.352 | 4.778 | 36,704 |
| 30 | 60,360 | 2,973.6 | 42.9 | 11.387 / 0.421 | 31.712 / 30.302 | 3.984 / 8.197 / 0.879 | 13.135 | 66,488 |
| Idle | 0 | — | — | — | — | 0.065 / 0.109 / 0.075 | 0.265 | 21,128 |

The 30-turn control p95 from emission increased from 19.381 to 31.712 ms while first text fell from 18.938 to 11.387 ms. The delivery source and HTTP driver were unchanged between these revisions. The observed SQLite call count changed from 39,222 to 61,738. Timing affects which due events arrive together. These single runs cannot isolate a cause or establish a sustained change. The adapter remains the largest CPU component. The 60-second idle interval observed six heartbeats and 31 claims. This producer drives the durable outbox directly. Concurrent CLI memory and the five-round checked comparison are separate measurements.

## D52 verification costs, 2026-12-28

[Diagnostic e33cc53](https://github.com/ticoteam/runner-rattle/actions/runs/52332063722) passed all four groups. [Raw measurements](results/d52-checks.jsonl) combine numeric phase records from artifacts 18065606696, 18065303412, 18066510507 and 18065362978, adding the lane name. Each standard hosted x86-64 Ubuntu job had four cores. These were unoptimized rustc projections. The test process, synthetic hub, supervisor and waited children contribute to CPU, I/O and context switches. Peak RSS is the maximum single process in KiB. Neither that maximum nor summing per-test peaks gives simultaneous group memory. Suite times include the individual phases.

| Phase | Wall s | User s | System s | Mean cores | Peak KiB | File blocks in / out | Switches voluntary / involuntary |
|---|---:|---:|---:|---:|---:|---:|---:|
| Restart request and replacement | 11.363 | 0.274 | 0.104 | 0.033 | 21,832 | 0 / 1,000 | 11,908 / 3 |
| Drain with five held polls | 4.185 | 0.517 | 0.129 | 0.154 | 22,520 | 0 / 3,280 | 4,307 / 181 |
| Four turn-user scenarios | 7.226 | 0.536 | 0.159 | 0.096 | 22,192 | 0 / 4,704 | 4,799 / 17 |
| Wire and grant timing | 34.452 | 1.677 | 0.436 | 0.061 | 30,212 | 472 / 3,656 | 36,536 / 18 |
| 30 overlapping Pi fixtures | 2.931 | 1.189 | 0.447 | 0.558 | 27,036 | 0 / 16,808 | 9,478 / 700 |

The drain phase includes preparing the saved session and waiting for two input polls per active child. From the first update request until the last result, [D50](https://github.com/ticoteam/runner-rattle/actions/runs/52330966752/job/161849649091) took 9.994 s and [D52](https://github.com/ticoteam/runner-rattle/actions/runs/52332063722/job/161853408890) took 1.071 s. The same five attempts reached the hold and renewed in each run. This single regression comparison isolates an unanswered poll at a one-second drain deadline. It does not estimate normal service latency.

## Compiler bootstrap at 2a9ab58

[First compiler job](https://github.com/ticoteam/runner-rattle/actions/runs/52283973220/job/161690779109) on standard GitHub-hosted ubuntu-24.04 x64 began at 11:19:01 UTC on 2026-12-28 and ended at 16:23:06. Stage 0 began at 11:19:26 and stage 1 at 11:35:22. The reference implementation processed 509 syntax batches and 2,679 MIR batches. The command finished before its checkpoint. The [next job](https://github.com/ticoteam/runner-rattle/actions/runs/52283973220/job/161866858014) restored the completed cache of 19,747,179 bytes.

| Wall s | User s | System s | Average cores | Peak process RSS KiB | Exit |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 18,227.29 | 42,604.32 | 5,838.76 | 2.658 | 7,650,432 | 0 |
| [2,040.60](https://github.com/ticoteam/runner-rattle/actions/runs/52283973220/job/161866858014) | 3,706.70 | 29.55 | 1.831 | 6,305,892 | 0 |
| [327.22](https://github.com/ticoteam/runner-rattle/actions/runs/52283973220/job/161888017078) | 638.51 | 26.83 | 2.033 | 429,560 | 0 |

Rows are reference compiler, compiler with prover and development compiler. The second job ended at 16:57:36 UTC. The third restored the 118,321,652 byte prover cache and ran from 16:57:39 to 17:03:26. The bootstrap workflow predates the extended resource recorder. Its GNU time output omits I/O and context switches. Peak RSS is the largest process observation across the command tree. The compiler uses the pinned bootstrap's own trust assumptions. It provides no checked result for the runner.

## First stage 1 runner object

[1c03193 on GitHub-hosted Ubuntu x64](https://github.com/ticoteam/runner-rattle/actions/runs/52338287171/job/161874676969) restored the reference compiler, generated the standard library interfaces and compiled the runner sources with tests enabled on 2026-12-28. The [raw phase records](results/d62-bootstrap-object.jsonl) include user and system CPU, page faults, block I/O and context switches.

| Bootstrap source diagnostic | Wall s | CPU s | Peak process RSS KiB | Exit |
| --- | ---: | ---: | ---: | ---: |
| Library interfaces | 213.733 | 213.712 | 263148 | 0 |
| Runner interface | 5.734 | 5.733 | 164148 | 0 |
| Runner object with tests | 50.857 | 50.849 | 249396 | 0 |

This uses the baseline code generator with one compiler thread. Stage 1 lacks a prover. These phases exclude linking, execution, proof checking and optimized builds. They are outside the comparison rounds.

## Fixed-point compiler and silent update

[The fourth bootstrap job](https://github.com/ticoteam/runner-rattle/actions/runs/52283973220/job/161891575072) restored a 131,970,072 byte development cache and recursively compared stages 4 and 5. Their outputs matched. SHA-256 of the resulting compiler was `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`. The job ran from 17:03:30 to 17:10:20 UTC. The command took 382.29 wall s, 631.78 user s and 43.12 system s, averaging 1.766 cores with peak process RSS 445,344 KiB. Exit was zero. All four bootstrap jobs spanned 5 h 51 min 19 s, including the gaps between jobs. The bootstrap cost is separate from builds using the saved compiler.

[Diagnostic 77990a0](https://github.com/ticoteam/runner-rattle/actions/runs/52343495541/job/161892581843) used an accelerated planned drain on the synthetic loopback fixture. The resumable QA turn reached completion at 1.030 s against a 1 s limit. Replacement ran its continuation and 49 peers for 51 starts in total. The stateless QA turn took 4.029 s against a 4 s limit. After a simulated update failure, the original runner finished all 49 peers for 50 starts in total. Each case observed two requests with identical completion key and bytes, exactly one launch per attempt and synchronized SQLite state. The test leaves a 200 ms settling interval for an outstanding claim and holds the completion reply for 400 ms before dropping it. These are single diagnostic examples. No release, real installer or original runner was used.

## First Rattle theorem builds, 2026-12-28

Both failed attempts restored the fixed-point compiler and started without a Bazel application cache on four-core hosted Ubuntu x64 workers. These are the proof-build phases only. [Raw measurements](results/d72-d74-checked.jsonl) retain the separate native helper compilation and dependency fetch, processor time, I/O blocks and switches for each job. RSS is the maximum single process observed by wait4. CPU includes waited children.

| Test crate | Wall s | User + system s | Mean cores | Peak KiB | Input / output blocks | Voluntary / involuntary switches | Exit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [5cd9d62](https://github.com/ticoteam/runner-rattle/actions/runs/52344315495/job/161895840476) | 827.25 | 2854.84 + 97.29 | 3.57 | 9,057,932 | 305,072 / 17,594,504 | 667,820 / 1,143,676 | 1 |
| [eceadaa](https://github.com/ticoteam/runner-rattle/actions/runs/52345441288/job/161899577170) | 652.63 | 2291.63 + 70.95 | 3.62 | 9,139,324 | 95,496 / 13,071,304 | 492,792 / 922,530 | 1 |

[997fb80](https://github.com/ticoteam/runner-rattle/actions/runs/52348209480/job/161909179768) passed the checked test-crate build step from 17:32:51 to 17:46:12 UTC. Those 801 seconds are GitHub step duration. They exclude application builds, test execution and the benchmark. The first standard-library action cache appeared at 17:45:24 UTC with 1,561,977,442 compressed bytes. A successful save says nothing about the next job's action hit rate.

### Handling incomplete samples

From D100, independent measurements continue after a failed command. The debug
and optimized suites require their own build and the reaper. Neither requires
a successful unit or proof phase. An edited build must restore the baseline
fingerprint before later builds. A missing reaper prevents subprocess workloads.
The phase file retains exit codes, the summary lists failures, and the worker
still fails. A failed worker cannot contribute to a complete comparison.
The report controls inject failing exit codes in a separate temporary directory
to check scheduling. Those controls contribute no timings to a study.

### Frozen checked comparison A

The application, test suite and helper are pinned to
[5b4aea1](https://github.com/ticoteam/runner-rattle/actions/runs/52350396187).
The separate workflow revision provides the sampling and reporting scripts.
The worker checks both revisions and verifies the compiler digest. All
five cold workers start with empty application caches. The first successful
cold cache reservation seeds the five warm workers, with the sample number
written inside that cache. A sibling failure cannot block warm scheduling.
Only an exact cache match in the same run and attempt is accepted.
The cache contains separate debug, proof and optimized action directories.
A missing seed, failure, mixed inputs or missing sample prevents a complete
result. The source stamp includes the pinned C reaper and Python adapters.
This cohort predates selective child cleanup.

Each overlap sample records per-role RSS, PSS and process user and system
CPU through the barrier at kernel tick precision. The scan is sequential
while all children wait. Full-command wait4 measurements include teardown,
child time, block I/O and context switches. HTTP samples account separately
for hub, adapter including SQLite, and runner. See the phase exits in the
worker artifacts. No shared Pi pilot times enter this study.

### First complete checked results on 2026-12-28

[5b4aea1](https://github.com/ticoteam/runner-rattle/actions/runs/52350396187/job/161916685087)
passed the complete job on Ubuntu 24.04 x86-64 with four cores and
16,367,500 KiB RAM. The job queued for 3 seconds and ran for 2,991 seconds
from 17:44:33 to 18:34:24 UTC. This is a single warm standard-library
observation. It precedes [the independent five-round study](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170).
All listed commands exited zero. The [resource records](results/d81-checked.jsonl)
also include I/O, context switches, faults and selected nested phases.

| Phase | Wall s | User s | System s | Average cores | Peak process KiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| External reaper build | 1.08 | 0.06 | 0.04 | 0.09 | 28,580 |
| Dependency fetch | 32.94 | 34.93 | 3.28 | 1.16 | 580,028 |
| Restored standard library | 6.25 | 19.72 | 1.28 | 3.36 | 518,416 |
| Test crate with proofs | 233.27 | 756.03 | 26.93 | 3.36 | 12,383,412 |
| Checked application | 276.85 | 804.74 | 34.36 | 3.03 | 10,321,948 |
| Unit target including build work | 282.08 | 865.06 | 39.45 | 3.21 | 12,624,084 |
| Optimized application | 499.66 | 1,467.91 | 61.63 | 3.06 | 10,576,280 |
| Checked functional suite | 793.56 | 63.43 | 36.81 | 0.13 | 113,276 |
| Optimized functional suite | 796.00 | 65.49 | 37.95 | 0.13 | 114,564 |

These are wait4 command measurements, including waited descendants. The
suite exercises real delays and includes the hub, fake providers, adapters,
Git, test harness and model checker. Its wall time cannot measure the
runner's throughput or the effect of optimization. The tests and source at
this revision predate D82 and later changes.

### Optimized edit follow-up

The original study changes only the checked debug target. The separate
[optimized workflow](../.github/workflows/optimized-edit.yml) requires a
successful cold seed from attempt 1 of run 52359842170. Once it exists, a
trusted branch push recording that run number in `ci/optimized.seed` starts
five Ubuntu x64 workers with fail-fast disabled. Each restores the same
immutable cache, builds the original optimized target, repeats that build,
changes only the release string, regenerates the fingerprint and rebuilds
without a shared action cache. The no-op must retain the binary digest.
Both the edited digest and source fingerprint must change. The program must
report the exact computed fingerprint and expected release at every stage.
Keep these measurements out of the original cohort totals.

The ordinary checked workflow also takes a sample once per minute while
running its Bazel unit command. The sample records host memory and swap,
cumulative VM page counters, pressure and coarse activity of live descendants.
CPU ticks for exited processes disappear from these snapshots. Use the final
wait4 record for command totals. The samples do not run in the frozen study.

## Development baseline A1, 2026-12-28 UTC

The [original runtime job](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170/job/161948649806) failed. The voice-hints interval was 2.873 s against the 2.9 s floor. The full suite and the job remain failed. The [separate audit](https://github.com/ticoteam/runner-rattle/actions/runs/52374240022) read that same artifact as data, verified the two failure records and required complete independent five-round groups. [Machine-readable results](results/a1-runtime.json) include each round, median and range. The optimized application was 5b4aea1, 8,368,928 bytes, fingerprint c8f05ee37c839e2f, under driver 1b85743. This development baseline predates later managed-flow fixes.

Here are medians of per-round p95 times in milliseconds, upload counts and measured total CPU seconds. Each HTTP round delivered 2,000 deltas and 2,012 total rows per turn, checked at rest and against the loopback hub. The audit reconstructs nearest ranks from raw generated, emitted and committed timings. A first-event p95 at one or ten turns is the maximum of that small sample.

| Turns | Policy | First emitted p95 | Control emitted p95 | First committed p95 | Control committed p95 | Uploads | CPU s |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | fixed | 46.000 | 110.046 | 45.141 | 49.451 | 538 | 1.042 |
| 1 | adaptive | 2.154 | 95.673 | 0.481 | 3.498 | 315 | 0.926 |
| 10 | fixed | 63.947 | 109.444 | 55.641 | 41.105 | 4,924 | 7.043 |
| 10 | adaptive | 8.815 | 91.132 | 4.202 | 6.448 | 502 | 4.334 |
| 30 | fixed | 115.583 | 366.131 | 75.748 | 244.738 | 5,322 | 9.562 |
| 30 | adaptive | 48.193 | 121.300 | 0.852 | 41.050 | 1,313 | 6.658 |

At 30 turns the adaptive control emitted p95 ranged from 37.542 to 169.385 ms and fixed from 132.071 to 641.712 ms. The ranges overlap. Corresponding adaptive median CPU charges were 1.295 s for the runner, 4.457 s for the adapter and 0.922 s for the hub. The adapter is a material part of the measured cost. Idle total CPU was 0.268 s over 60 s. Startup took 521 µs for the standalone probe.

A separate managed Pi barrier held 1, 10 or 30 generated providers simultaneously. The median combined PSS of runner, supervisor and reapers was 19,775, 22,302 and 28,497 KiB respectively. With providers and hub included it was 38,814, 89,538 and 199,152 KiB. These totals sum each barrier snapshot before taking medians. At 30 the individual role medians were 7,012 KiB runner, 18,227 supervisor, 3,238 reapers, 158,639 providers and 12,016 hub. The HTTP event generator and this managed overlap experiment exercise different paths. Neither measures a live provider.

### How much did the frozen edit rebuild?

[Cold worker 5](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170/job/161948650162) finished at 20:12:16 UTC. Clean debug took 968.379 s, the no-op 32.611 s and the one-line edit 945.165 s. The original and edit each reported five internal processes and 54 sandboxed actions. The edit began after the functional suite in a fresh batch invocation. Its command retained the repository cache but omitted the disk action cache. The log shows the core interface at 19:14:00 UTC, core contracts and theorem, global, OS and alloc proofs, std contracts at 19:18:29, runner.tests theorem at 19:19:02, std theorem and typing at 19:26:14 and 19:28:57, and runner verdict at 19:29:18. This is direct evidence that dependency work repeated. Elapsed time alone cannot identify the contribution of each changed condition.

The separate cache control uses one GitHub-hosted worker per build mode. Each starts from the unedited seed restored into its own temporary workspace. It uses the same batch invocation, jobs, repository cache, disk cache and target for three successive builds. The edit must change the release response to dev-probe and change both hashes. A one-use mark prevents reusing an edited working copy. No worker saves its cache. These diagnostic results are separate from both the original five-round study and its optimized-only follow-up.

Both controls passed on 5b4aea1 under driver 4c25a22 with the unedited seed from run 52359842170. Each row is one observation in seconds, including Bazel startup. A separate command verified each release response. The unchanged builds matched byte for byte, the edit changed the source fingerprint and executable digest, and restoring the source restored the original stamp.

| Cache control | Restored build | No-op | Edited build | Edited maximum single-process RSS in KiB |
|---|---:|---:|---:|---:|
| [Debug](https://github.com/ticoteam/runner-rattle/actions/runs/52376963595/job/162007352941) | 7.064 | 5.826 | 512.892 | 12,142,628 |
| [Optimized](https://github.com/ticoteam/runner-rattle/actions/runs/52376963595/job/162007352348) | 11.364 | 7.905 | 728.547 | 11,747,156 |

In both modes Bazel reported 54 disk hits on restore and 58 action hits on the no-op. Each edit had 52 action hits, two internal actions and five sandboxed actions. The five remaining actions took minutes. Timing one worker per mode cannot establish how much of the difference comes from cache policy, command order or variation between machines.

### Executable identity

The [independent build ID check](../tests/build_id.py) reads the tracked
application, proofs, specs, lemmas, harnesses, build rules, stamp tool and
three process helpers from the development checkout. It frames each sorted
path with its byte length and content, then compares the first 16 hexadecimal
digits from the system SHA-256 utility with the executable's response.
It also checks the stamp generator on a disposable copy, changing five
inputs separately and verifying that a documentation edit leaves the ID
unchanged. This follows the [reference test](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/main.rs#L697)
with a Rattle-specific manifest. Compiler, flags, machine and executable
digest remain separate provenance fields. The additional check postdates
the frozen studies. The [ab296f2 core diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52393921115/job/162065155154)
confirmed agreement, documentation exclusion and all five changes.

### Frozen development baseline, cold builds

These results use 5b4aea1 and the pinned fixed-point compiler. The
compiler itself was restored, while application and dependency caches
started empty. The original [worker 1](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170/job/161948650334)
and [worker 2](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170/job/161948650330)
lost contact. Neither has a complete sample. A2 uses b80695e to
record pressure and publish intermediate checkpoints on their replacements.
A1 used 1b85743. All five successful samples recorded matching debug
and optimized hashes respectively. Every listed phase exited zero.
The median combines three original workers with two instrumented
replacements. Times are seconds. The edit omitted the disk cache.

| Worker | Fetch | Debug | No-op | Unit | Suite | Edit | Proofs | Optimized | Optimized suite |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [A2 replacement 1](https://github.com/ticoteam/runner-rattle/actions/runs/52369631509/job/161982166217) | 49.878 | 1041.783 | 23.885 | 339.020 | 794.792 | 988.516 | 720.736 | 1042.475 | 785.245 |
| [A2 replacement 2](https://github.com/ticoteam/runner-rattle/actions/runs/52369631509/job/161982165947) | 45.465 | 1482.463 | 31.069 | 506.249 | 817.557 | 1428.138 | 1062.377 | 1514.484 | 809.716 |
| [A1 worker 3](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170/job/161948650570) | 34.093 | 1032.369 | 23.400 | 347.400 | 801.040 | 1031.945 | 701.139 | 1032.231 | 793.419 |
| [A1 worker 4](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170/job/161948650590) | 39.098 | 1238.609 | 33.330 | 434.366 | 844.336 | 1210.886 | 863.151 | 1254.100 | 859.298 |
| [A1 worker 5](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170/job/161948650162) | 36.325 | 968.379 | 32.611 | 322.351 | 801.234 | 945.165 | 675.575 | 958.005 | 785.643 |
| Mixed median | 39.098 | 1041.783 | 31.069 | 347.400 | 801.234 | 1031.945 | 720.736 | 1042.475 | 793.419 |

### Separate optimized edits

Driver 5347da1 used the same 5b4aea1 application and unedited A1 cold-5
seed on five workers. The [first attempt at sample 1](https://github.com/ticoteam/runner-rattle/actions/runs/52376411287/job/162005469706)
lost contact. The rerun provided one new sample. The other four workers
below retain their original job identities. Each successful worker recorded
a matching baseline and no-op, a changed executable and source ID, the
expected release response and a restored source. These seconds are separate
from A1 and A2 totals. The edit again omitted the disk cache.

| Worker | Restored optimized | No-op | Optimized edit |
| --- | ---: | ---: | ---: |
| [1, attempt 2](https://github.com/ticoteam/runner-rattle/actions/runs/52376411287/job/162043720753) | 8.241 | 6.692 | 1132.399 |
| [2](https://github.com/ticoteam/runner-rattle/actions/runs/52376411287/job/162005469475) | 6.786 | 6.018 | 945.924 |
| [3](https://github.com/ticoteam/runner-rattle/actions/runs/52376411287/job/162005469656) | 6.760 | 6.126 | 961.547 |
| [4](https://github.com/ticoteam/runner-rattle/actions/runs/52376411287/job/162005469021) | 6.705 | 5.855 | 1313.318 |
| [5](https://github.com/ticoteam/runner-rattle/actions/runs/52376411287/job/162005469527) | 10.362 | 8.909 | 1484.697 |
| Median | 6.786 | 6.126 | 1132.399 |

### A1 restored builds

All five warm jobs in [52359842170](https://github.com/ticoteam/runner-rattle/actions/runs/52359842170)
passed. The overall run failed. Cold workers 1 and 2 disconnected, and the
runtime worker failed a separate voice timing assertion. The original
report retained these [five warm observations](results/a1-warm.json)
independently. They used application 5b4aea1, driver 1b85743, the same
unedited cold-5 seed, and separate x86-64 Linux workers. Values are seconds.

| Operation | Median | Range |
| --- | ---: | ---: |
| Job creation to start | 3 | 3–4 |
| Compiler restore | 2 | 1–3 |
| Application cache restore | 244 | 179–265 |
| Launcher | 7.088 | 3.046–13.301 |
| Reaper compile | 0.232 | 0.189–2.761 |
| Dependency fetch | 20.029 | 10.060–26.742 |
| Restored debug build | 7.568 | 6.235–9.506 |
| Debug no-op | 6.473 | 5.600–8.315 |
| Unit test command | 6.853 | 5.912–9.420 |
| Checked application suite | 797.663 | 789.942–811.939 |
| Debug edit with disk cache omitted | 1,092.199 | 1,001.674–1,377.690 |
| Restored proof target | 11.445 | 7.617–12.880 |
| Restored optimized build | 7.115 | 6.288–9.441 |
| Optimized application suite | 796.203 | 791.917–805.406 |
| Job duration | 3,034 | 2,947–3,271 |
| Run creation to warm result, including waiting for cold jobs | 9,861 | 9,774–10,099 |

GitHub returned zero billable milliseconds for each of these jobs. Actual
cost is unknown. Debug executables were 4,971,488 bytes, optimized
executables 8,368,928 bytes. The edit command exercised additional actions
when it omitted the disk cache. Its timing cannot isolate the cost of
changing a single source line under constant cache settings. The
[paired driver](../ci/paired/README.md) keeps the flags fixed and records
transfer cost on the same machine.

### Successful development CI observations

The following are distinct revisions, with the checked standard library action cache restored. All six commands in each row exited zero. Wall times are seconds. RSS is the maximum single-process reading across the six commands, in KiB. Both proof and unit phases include compilation. These are development checks and cannot substitute for repeated verification of a single candidate.

| Revision and run | Proof build | Debug | Checked suite | Unit | Optimized | Optimized suite | Max RSS |
|---|---:|---:|---:|---:|---:|---:|---:|
| [76236e3](https://github.com/ticoteam/runner-rattle/actions/runs/52358882369) | 287.787 | 317.100 | 915.969 | 349.995 | 636.389 | 916.810 | 13,133,232 |
| [0a7097d](https://github.com/ticoteam/runner-rattle/actions/runs/52359268728) | 252.106 | 296.541 | 917.830 | 299.484 | 562.128 | 909.417 | 13,196,668 |
| [410aa47](https://github.com/ticoteam/runner-rattle/actions/runs/52365059311) | 248.394 | 274.014 | 1012.065 | 326.254 | 568.663 | 997.509 | 13,480,968 |
| [b80695e](https://github.com/ticoteam/runner-rattle/actions/runs/52369631487) | 290.172 | 318.727 | 1085.062 | 351.773 | 607.218 | 1071.782 | 13,628,908 |
| [f058aed](https://github.com/ticoteam/runner-rattle/actions/runs/52372383243) | 278.636 | 295.046 | 1090.236 | 319.376 | 592.137 | 1072.426 | 13,567,152 |
| [0c862b5](https://github.com/ticoteam/runner-rattle/actions/runs/52372851981) | 269.221 | 275.054 | 1089.716 | 314.445 | 581.818 | 1087.518 | 13,484,260 |
| [b5e61e9](https://github.com/ticoteam/runner-rattle/actions/runs/52395124224) | 280.985 | 323.799 | 1166.326 | 364.716 | 603.831 | 1153.572 | 14,021,552 |

### Matched application and test inputs at 28ceb1f

Both runs restored the standard library actions. All six commands exited
zero. Times are in seconds and peak process RSS is in KiB.

| Revision and run | Proof build | Debug | Checked suite | Unit | Optimized | Optimized suite | Max RSS |
|---|---:|---:|---:|---:|---:|---:|---:|
| [28ceb1f](https://github.com/ticoteam/runner-rattle/actions/runs/52387324325) | 361.682 | 387.549 | 1175.849 | 432.551 | 802.786 | 1174.022 | 14,242,544 |
| [e733fb8](https://github.com/ticoteam/runner-rattle/actions/runs/52389704934) | 396.466 | 411.780 | 1193.630 | 562.284 | 915.537 | 1183.792 | 14,015,224 |

The first 28ceb1f workflow ran from 21:16:31 to 22:31:42 UTC on
2026-12-28, 4,511 seconds from creation to result. GitHub reported zero
billable Ubuntu milliseconds. Actual cost is unknown. The worker had
four cores and 16,366,484 KiB RAM. The dependency fetch took 38.126 s
and standard library verification with restored actions took 8.492 s.
The source ID was `a9d4b85e197c50db`. The [five-pair study](../ci/paired/README.md)
uses a different cache protocol and should be reported separately.

### Repeat verification at 359be6f

Both native workflows used the same commit, tests and driver. All six
phases exited zero in both runs. The timings below include the model and
negative-control checks inside both application suites. The source predates
the next study's moved-checkout and push attribution changes.

| Run | Proof build | Debug | Checked suite | Unit | Optimized | Optimized suite | Max RSS KiB |
|---|---:|---:|---:|---:|---:|---:|---:|
| [First](https://github.com/ticoteam/runner-rattle/actions/runs/52379512857) | 282.374 | 299.398 | 1141.141 | 385.180 | 645.926 | 1140.849 | 14,131,492 |
| [Repeat](https://github.com/ticoteam/runner-rattle/actions/runs/52380158529) | 266.642 | 279.056 | 1131.837 | 320.066 | 558.190 | 1127.866 | 13,917,252 |

### Proof action diagnosis

[Combining the targets](https://github.com/ticoteam/runner-rattle/actions/runs/52372852089/job/161993270559) with one Bazel job still ran two distinct theorem actions for runner.tests, at 72/87 and 75/87. Running the unit binary took 0.6 s. The single build job does not explain the older host disconnects. No proof target was removed.

These successful unit runs sampled at most one live compiler at once.
The samples are about a minute apart and can miss peaks. The host counters
span the first through last sample, while wall time includes the whole
watcher invocation.

| Run | Watcher s | Samples | Peak compiler RSS KiB | Peak host swap used KiB | Host full memory stall s | OOM kill delta |
|---|---:|---:|---:|---:|---:|---:|
| [b1b6edb](https://github.com/ticoteam/runner-rattle/actions/runs/52364779785) | 538.80 | 9 | 9,077,624 | 4,857,244 | 35.504 | 0 |
| [410aa47](https://github.com/ticoteam/runner-rattle/actions/runs/52365059311) | 326.41 | 6 | 11,583,892 | 1,232,576 | 9.992 | 0 |
| [28ceb1f](https://github.com/ticoteam/runner-rattle/actions/runs/52387324325) | 432.63 | 8 | 9,233,468 | 203,528 | 4.252 | 0 |
| [e733fb8](https://github.com/ticoteam/runner-rattle/actions/runs/52389704934) | 562.42 | 10 | 11,077,600 | 3,167,720 | 30.530 | 0 |

These observations cannot establish the cause of the disconnected jobs.
The [isolated diagnostic](../diagnostics/unit_pressure.py) keeps three
Bazel jobs, the frozen compiler and both theorem actions. The
[pinned rule](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/bazel/proofs.bzl#L110-L130)
couples the thread change from 12 to 4 with an increase in the theorem
memory reservation from 3,520 to 10,000 MB. The reservation controls
scheduling. It does not cap RSS. A single matched pair can flag a
promising setting but cannot estimate a disconnection rate.

### Isolated proof and unit diagnostic

[Run 52403180317](https://github.com/ticoteam/runner-rattle/actions/runs/52403180317)
used driver b5d2993 and two disposable four-core x86-64 GitHub-hosted
workers reporting AMD EPYC 9V74. Default had 16,367,500 KiB RAM and large
had 16,367,508 KiB. Both started from 28ceb1f with the same fixed-point
compiler, restored standard library cache and three Bazel jobs. Only
the large worker added `large = True` to the runner declaration in its
disposable checkout. This changed the source ID from `a9d4b85e197c50db`
to `80eb1d4832787fa3`. The action graph confirmed 12 threads and 3,520 MB
on default and 4 threads and 10,000 MB on large for both
`runner.tests.theorem` and `runner.tests.linked-theorem`.

| Worker | Phase | Wall s | CPU s | Peak process RSS KiB | Samples | Peak host swap used KiB | Full memory stalls s |
|---|---|---:|---:|---:|---:|---:|---:|
| [Default](https://github.com/ticoteam/runner-rattle/actions/runs/52403180317/job/162096547658) | Proofs | 304.909 | 1,005.720 | 14,046,608 | 21 | 454,044 | 3.229 |
| [Large](https://github.com/ticoteam/runner-rattle/actions/runs/52403180317/job/162096547889) | Proofs | 281.031 | 941.765 | 11,577,704 | 19 | 84 | 0.923 |
| Default | Unit | 370.020 | 1,171.774 | 14,013,460 | 25 | 113,676 | 0.660 |
| Large | Unit | 364.063 | 1,114.764 | 11,252,820 | 25 | 938,660 | 4.085 |

All four commands exited zero. Each unit job explicitly executed one
test target with result caching disabled. Its harness took 1.5 s on
default and 1.3 s on large. Peak process RSS from wait4 fell 17.6% for
proofs and 19.7% for units. The separate 15-second samples saw at most
one compiler and no increase in host OOM kills. During units the large
worker recorded more host swap use and full memory stalls. These host
counters cover only the sampled interval. Neither disconnect prevention
nor the effect of threads alone can be inferred. This diagnostic stays
outside the five numbered pairs and the ordinary checks.

### Managed Pi pilot

The study coordinator reported all nine Rattle cases passing in the [single-worker pilot](https://github.com/ticoteam/runner-rattle/actions/runs/52377904395/job/162010573014), including 41 byte-identical retries. This used application 410aa47 on an EPYC 7763. At 30 turns the first text p95 ranged from 49 to 55 ms across cases. Tool p95 ranged from 96 to 101 ms.

| 30-turn case | Process tree CPU s | Peers before final frames, CPU s | Separate driver CPU s | Runner, supervisor and reapers at barrier, PSS KiB |
|---|---:|---:|---:|---:|
| Text | 14.836534 | 3.911335 | 1.150292 | 29,064 |
| Tools | 14.767798 | 3.992182 | 1.258513 | 29,056 |
| Lost receipts | 14.790891 | 3.959009 | 1.246492 | 29,069 |

The tree includes the Python provider peers and excludes the driver. Peer reporting stops before the last messages. Subtracting peer CPU therefore still includes some peer work. There is no separate runner, supervisor or reaper CPU figure for this pilot. The PSS measurement covers 32 processes and excludes the peers. Differences from the A1 direct HTTP measurement include the provider transport, turn scheduling, coalescing and process management.

The A1 managed overlap experiment did sample CPU by role, up to the barrier
only. At 30 turns the median user and system seconds were 0.02 and 0.03
for the runner, 0.10 and 0.04 for the supervisor, 0.37 and 0.00 for the
providers, and 0.09 and 0.05 for the hub. Both reaper columns were 0.00 at
the process clock's resolution. These five-round medians describe startup
and overlap. They cannot apportion the later common pilot's streaming cost.

An optional measurement in [overlap.py](../ci/overlap.py) takes a final
`stream` argument after the binary, turn count and round. It keeps each
provider alive until the hub has received all 2,000 uniquely ordered
fragments per turn. [The second sample](../ci/stream_roles.py) subtracts
per-process CPU ticks taken before release from ticks after receipt,
checking that all five process groups still have the same members.
The hub includes the driver and observation overhead. Timings exclude
the final provider messages, completion delivery and shutdown. At-rest
equality and terminal messages are checked after sampling. Interval CPU
can include time waiting for the last provider and scanning process data.
Both optional modes omit tools and lost replies.

| Mode argument | Emission per provider | Output file |
| --- | --- | --- |
| Omitted | Original single fragment | `measurements/overlap-TURNS-ROUND.json` |
| `stream` | Burst of 2,000 eight-byte fragments | `measurements/stream-TURNS-ROUND.json` |
| `paced` | 2,000 nine-byte fragments on 10 ms deadlines | `measurements/paced-TURNS-ROUND.json` |

For a 30-turn first round in the prepared disposable measurement job, the
two commands are below. The application binary, supervisor, child reaper
and fixtures must come from the recorded application revision. The two
Python measurement files come from the recorded driver.

```sh
MEASURE_FLAVOR=managed-stream python3 ci/overlap.py bazel-bin/runner.optimized 30 1 stream
MEASURE_FLAVOR=managed-paced python3 ci/overlap.py bazel-bin/runner.optimized 30 1 paced
```

The paced provider sends its first fragment immediately and schedules
the last at 19.990 seconds on its monotonic clock. Late writes do not move
later deadlines. The record includes emission durations, maximum lateness
and counts of writes at least one interval late. Both the last send and
the hub receipt must reach the final deadline before the test can pass.
The paced second barrier allows 140 seconds including emission.

### Managed Pi observations at 30 turns

The [alternating comparison](https://github.com/ticoteam/runner-rattle/actions/runs/52389704982/job/162050855617)
ran both optimized applications on one four-CPU AMD EPYC 9V45 worker.
Workflow e733fb8 used the same 2a6cc18 sampler for six rounds at 1, 10 and
30 turns on both schedules. All 72 observations passed. The following
tables cover the 24 observations at 30 turns. Each recorded 60,000
ordered fragments, exact delivery and exit zero. The [reader](../ci/stream_report.py)
specifies the file identities, timing checks and paired aggregation.

CPU times below are medians in seconds between barriers. The combined
column sums runner, supervisor and reapers within each observation before
taking the median. The zero reaper deltas are at the process clock's
resolution. The fake peers and the hub are separate.

| Schedule | Revision | Runner | Supervisor | Reapers | Combined (range) | Fake peers | Hub and driver |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: |
| 10 ms | 410aa47 | 3.305 | 3.785 | 0 | 7.030 (6.81–7.68) | 1.165 | 0.480 |
| 10 ms | 28ceb1f | 3.355 | 3.855 | 0 | 7.210 (6.80–7.65) | 1.210 | 0.480 |
| Burst | 410aa47 | 0.210 | 0.395 | 0 | 0.605 (0.58–0.63) | 0.285 | 0.045 |
| Burst | 28ceb1f | 0.170 | 0.380 | 0 | 0.550 (0.54–0.57) | 0.290 | 0.045 |

| Schedule | Paired change in combined CPU, seconds | Earlier combined PSS, KiB | Later combined PSS, KiB | Paired PSS change, KiB |
| --- | ---: | ---: | ---: | ---: |
| 10 ms | +0.115 | 33,879.5 | 36,224 | +2,336.5 |
| Burst | −0.055 | 34,473.5 | 36,973.5 | +2,477.5 |

Each change is the median of six within-round differences. Combined PSS
at the second barrier increased in every pair. Much of that difference was
already visible before any fragments arrived. At the first paced barrier
median runner PSS rose from 7,194 to 9,020 KiB and supervisor PSS from
18,608 to 19,292 KiB. These samples do not isolate the cause or measure peak
memory. Combined burst CPU fell in all six pairs. Paced CPU increased in
four pairs and decreased in two. The 10 ms case gives no evidence of a
consistent CPU saving. Provider stdout handling, event queueing and JSON
transport remain in the supervisor. The experiment does not break down
their individual costs.
