# Delivery and restart evidence

The comparison target is [runner-rs at c4cf6bd113](https://github.com/ticoteam/tico/tree/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src). This implementation uses one exclusive journal per attempt. A newline commits a complete JSON transaction. An interrupted last write is trimmed before replay. Completed rows remain on disk. The in-memory queue holds only unacknowledged rows, preserving per-attempt order through asynchronous transport calls.

## Coverage

The initial [hosted Rust syntax diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52284665324) passed its delivery self-test and SIGKILL replay. This only covers the files and cases present in that revision. **Rattle outcomes remain pending.** No local compile, proof, test or benchmark ran during implementation.

| Reference surface | Rattle behavior and test | Remaining difference |
| --- | --- | --- |
| upload_pace.rs window, load, idle | Load, active and due in src/delivery.rt. checks::timing exercises the floor, ceiling, latency smoothing, idle expiry and renewed activity. | The owner supplies the process-wide active count. |
| AC3–AC5 first text, controls, age, counts, bytes, voice | checks::timing covers text after status, controls with older deltas, slow upload, usage, 64 KiB and 100 records. | Acknowledgement checkpoint deferral is checked logically. The two-runtime filesystem stall experiment remains open. |
| AC6–AC7 failed and lost answers | checks::outage scripts 503, committed response loss, forced early retry rejection, retransmission and sequence/content comparison. | The delay is one second, including forced passes. Reference drive passes may bypass it. |
| runner.rs flush, fitting and post_events | checks::sizing and compatibility exercise 1,800,000 bytes, 413 halving and the 422 planned_drain downgrade. Request keys include the sequence range. | Extra protection rejects acknowledgements beyond the sent prefix. Hub idempotency is required. |
| state.rs append, append_batch, pending_after, ack and finish | checks::durability rejects a partial batch, out-of-range ack, malformed committed line and torn UTF-8 suffix. Finish records last_seq and seals the attempt. | File-backed journal lacks SQLite or Python schema compatibility. Full replay reads the attempt file into memory. |
| state.rs recovery, runner.rs recover_output | checks::outage and durability preserve a saved completion, synthesize interruption when missing, skip live locks, skip historical or synced results, and retry completion. tests/delivery/test.sh kills a child before acknowledgement and compares the replay byte for byte. | Calling code owns burst checkout publication, stderr and file recovery. Failed scans leave unreadable journals untouched. Cross-process power loss is untested. |
| state.rs forget_old_runs | checks::retention creates 205 journals, retaining historical results and removing up to three old synced runs at each successful completion. | Creation time with modification-time fallback approximates SQLite row ordering. No database vacuum applies. |
| streamed.rs upload_bench | workload::bench drives request construction, JSON decoding and exact seq, kind and payload checks for both policies. | One deterministic event loop and an internal synthetic writer model omit HTTP and runtime thread scheduling. |

The two plain Rattle functions in src/delivery/bounds.rt specify the 50,000 to 1,000,000 microsecond clamp and a deadline no earlier than now, retry or pacing. Their proof obligations are pending. The contracts do not imply eventual delivery, file durability, absence of panics in the enclosing dialect code or transport correctness.

## Reproduction

Run only in a trusted GitHub-hosted ubuntu-24.04 x64 workflow against a checked executable. Invoke `tests/delivery/test.sh "$binary"` and `tests/delivery/run.sh "$binary" both 5`. The latter also accepts `sim` or `wall`. The optional third argument defaults to one round. All stores are temporary. Each raw output line represents one child. Multiple rounds alternate policy order and append per-column medians and ranges, leaving raw upload counts and measured durations intact.

Each of 1, 10 or 30 simultaneous turns starts 7 ms after the previous turn. The workload emits 2,000 text deltas, four pairs of tool transitions and four other events per turn at a 10 ms cadence with co-timed final records. The model reserves one writer for 3 ms plus 15 µs per uploaded event, and 1.5 ms per input poll on the one-second drive pass. Only the benchmark selects the fixed 50 ms policy. Its original drain behavior is approximated without a separate database writer.

The sim clock advances directly to the next wakeup and uses no disk. Wall mode waits on a monotonic clock and synchronizes the journal. Arrival times in both modes are scheduled writer completion times. Latencies compare those times with scheduled emission or actual batch commit. Percentiles use nearest rank, skipping the opening status for controls. Clock throughput and child elapsed throughput are separate. The child timing includes generation, checking and serialization, plus disk and waits in wall mode. CPU and peak RSS use Linux child resource accounting. Python launch and reporting overhead are outside the sample. Startup times a separate minimal CLI invocation. The runner comparison still needs equivalent transport workloads, repeated rounds and external baseline evidence.

## Implementation notes

On 2026-12-28 the first observed clock reading during source review was 11:14:47 UTC. The exact start was unavailable. Delivery code and harnesses were handed off around 11:22 UTC. A single delegated agent wrote these files with no further delegation. No compiler output, resource accounting for the agent, tokens, cache split or cost was available. The library splits filesystem methods across file.rt and control.rt, so reading the latter resolved uncertainty about locking and synchronization. Rust dialect support covers most container operations. The scalar contracts use plain Rattle to isolate arithmetic from I/O.
