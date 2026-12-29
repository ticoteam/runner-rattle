# Linux fixture process ownership

The reference [Claude parent](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/reap.rs) records provider and descendant exits. The [turn sweep](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/turn_sweep.rs) also deals with sessions, protected processes and background jobs.

## Process boundary

The 28ceb1f candidate has three external components. These counts are
source file sizes including comments and blank lines. They exclude the
Rattle executable, system libraries, interpreter, Git, test hub and fake
provider programs.

| Component | Lines | Bytes | Responsibilities outside Rattle |
| --- | ---: | ---: | --- |
| [supervisor.py](../supervisor.py) | 1,150 | 59,393 | Start and observe fixture processes, exchange pipe messages, constrain file and Git operations, dispatch SQLite calls and manage shutdown |
| [sqlite_bridge.py](../sqlite_bridge.py) | 257 | 16,019 | Execute fixed database operations and return rows or status through the supervisor |
| [child_reaper.c](../child_reaper.c) | 179 | 6,372 | Track a launched child and adopted descendants, forward signals and collect exits |

The three source files total 81,784 bytes. Their weight in the application
is better judged by [runtime measurements](performance.md). SQLite calls
executed in the Python process contribute to supervisor CPU. Reapers
are measured as a separate group. The Rattle process owns turn scheduling,
leases, retry decisions, provider protocol parsing, policy and recovery.
The pinned library lacks a general child process launcher. The bridge
also carries real implementation work for synthetic Git authorization
and storage, so measuring the Rattle executable alone understates the
cost of a managed turn.

Each fake provider or service launched through supervisor.py gets a separate [Linux C helper](../child_reaper.c) process. It registers as a Linux child subreaper, forks a single known fixture script and closes its copies of the provider's standard streams. When the script exits, this helper can see and wait only for its own children, including descendants adopted after the provider exited. It terminates remaining adopted children before returning the leader's status. The helper takes no pid or group to kill from the runner. Ordinary shutdown and escalation go to the recorded child handle. The runner never scans unrelated processes. Jobs return the fake worker's pid for the existing resident-memory sampler through a startup pipe.

The supervisor multiplexes child stdout, stderr, nonblocking stdin queues and Linux `pidfd` exit notifications in a single `selectors.DefaultSelector()` loop (`epoll` on Linux). If a wait fails, the supervisor reports it once and retries after 250 ms while retaining the child. When a child exits, the loop drains buffered output, including a final line without a newline, before reporting the exit. It does not wait for an inherited descriptor to close. The stderr tail retains at most 128 KiB and drops a partial first line after truncation. A bounded per-child stdin queue isolates a fixture that stops reading. Output backpressure still depends on the runner polling for events.

The runner allows up to 2 ms of delta batching during a 10 ms poll with at least two workers, once every worker has acknowledged visible output and none is in voice mode. This check follows the turn across process reuse. The supervisor ends the wait early when a control arrives. It identifies text deltas by their wire labels, so this is a scheduling heuristic.

The Rattle entry point accepts `--reap fixture-reap.status -- claude` through the supervisor only. The temporary status file is exclusively created. The child identifies itself there before running its synthetic script. Subsequent entries identify reaped children and signed exit codes. The Rattle code reads the leader status, returning 128 plus the signal number on signal termination. Shutdown requests TERM or INT and escalates after two seconds. In this fixture only, a KEEP request terminates the fake Claude leader while allowing descendants to finish naturally. Blocking the control signals before launch lets the helper forward requests that arrive before the child exists.

## Evidence and limitations

The trusted GitHub-hosted ubuntu-24.04 x64 job runs `python3 tests/pipes.py` and `python3 tests/reap/run.py "$binary"`. Fixtures cover blocked input, independent progress, a bounded diagnostic tail, ordered output and exit, immediate termination, inherited pipes in an orphaned session, provider naming, early and ordinary stop, explicit signal forwarding, KEEP, escalation and refusal of a substituted status path. All scripts, status files and processes belong to a private test root.

The helper's C implementation and Linux system calls, the supervisor's Python runtime, signal masks, scheduling, launch, process lifetime, pipe buffering and file I/O are outside Rattle verification. Include their resource costs for full-runner comparisons. The explicit reaper is a synthetic fixture and cannot execute arbitrary shell commands. The regular provider path sweeps leftover descendants unless a test opts into [synthetic background work](afterwatch.md) and the fake Claude provider transfers responsibility before exit. Production shell retention, external session marks, scanning a job left by a vanished supervisor, and UID-based or Docker sweeps remain gaps. There is no recovery guarantee after simultaneous unrecoverable OS or machine failure. The behavior on non-Linux platforms is untested.

The [hosted diagnostic 52294826736](https://github.com/ticoteam/runner-rattle/actions/runs/52294826736) passed all six reaper fixtures including KEEP. This tested the shared syntax subset. Checked compilation and proof results remain separate.

On 2026-12-28 at approximately 12:22 UTC the delivery contributor began this pass. The initial implementation reached central verification around 12:27 UTC. The key observation was that waiting for stdout EOF before waiting for the provider permitted a grandchild to hold the turn open indefinitely. Splitting wait and stream ownership also allowed separate tests for the final line and the parent's status. No new agents or local tests were used.

## Turn cleanup decisions

The [selection policy](../src/isolation/sweep.rt) compares the start identity of a synthetic process with tracked or marked identities. Explicit marks take precedence over session, group and scope hints. A reused group leader, protected launch, kept ancestry or zombie excludes a candidate. The table is bounded, with a finite ancestor walk even on malformed cycles. Counted commands are scrubbed before clipping, then summarized by frequency with a stable order for ties. Five commands fit in the structured report. Program names are available separately.

The [sweep fixture](../tests/isolation/sweep.py) feeds the launch sessions of four controlled fake children to this policy. The test driver applies decisions through supervisor handles only. It checks TERM, escalation, a stopped reader and two spared processes. A separate [pipe test](../tests/pipes.py) starts a replacement under the same handle after the fake Codex server exits and verifies its detached child has already gone. Production process discovery, marks from Docker, UID or cgroup membership, session tracking across unsampled forks and diagnostic delivery remain gaps. Recognizing a few synthetic key names is insufficient for real secret handling. No host process scan, real command line or process environment is collected. The sweep pass began around 12:44 UTC on 2026-12-28.

The sweep cases included in [hosted diagnostic 52298611040](https://github.com/ticoteam/runner-rattle/actions/runs/52298611040) passed. Their process and signal behavior is outside proof coverage.


## D8 reaper experiment

A second [Python sample](https://github.com/ticoteam/runner-rattle/actions/runs/52303162760/job/161754803428) found 126,514 KiB of reaper PSS at 30 simultaneous providers. The [D7 raw record](results/d7-overlap.jsonl) is the immediate control. The C helper replaces the per-attempt Python runtime while retaining the same ownership model. A shared reaper would need extra bookkeeping to identify which orphaned descendants belong to which attempt. The runner and the Python supervisor keep the existing control messages.

[The hosted build](../ci/reaper.sh) compiles the helper separately, restricts the interpreter to the hosted Python or the system Python, and reports the executable's size. The helper takes a private synthetic script, validates its location, registers the subreaper and invokes the interpreter in isolated mode. It is trusted external code. No proof covers the helper. Test both the guard conditions and the signal and adoption behavior before relying on its memory result.

In the [D8 diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52303532959) six reaper and six background scenarios passed. With 30 held providers the smaller reapers used 3,238 KiB PSS combined. See [memory attribution and limits](performance.md) for the matched samples and process boundaries.

### Cold launch failure and warm process checks

The generated reaper status file is created exclusively by the supervisor before launch. When creation fails, the caller records a sanitized process failure and releases the cold login hold. [The cold start fixture](../tests/cold.py) leaves an existing record at that location and offers another job. The pin opens the status file in its own reaper. Here the failing path starts neither a reaper nor a provider.

For a supervised Claude fixture the reaper also returns the child PID. The supervisor reads the two generated processes' Linux child lists, checks for a single worker thread and repeats the ownership check before reporting eligibility. The runner checks both before parking and before reuse. Inaccessible or unexpected state prevents reuse. A process can change after the last observation. This is a runtime observation outside the proof boundary.
