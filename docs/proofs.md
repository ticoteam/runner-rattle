# Checked build and proof boundary

**Compiler bootstrap completed on 2026-12-28. The checked test-crate build passed on 997fb80 after the first attempts failed.** The test crate passed at 17:46:12 UTC, the checked application at 17:50:59, units at 17:56:40 and the optimized application at 18:07:32. See the [checked job](https://github.com/ticoteam/runner-rattle/actions/runs/52348209480/job/161909179768) for the separate functional outcomes. The graph job runs a source spelling audit and resolves rules. The diagnostic job erases clauses and compiles a temporary projection with rustc. Neither executes a proof. A missed cache, missing verdict or interrupted proof is an unknown result.

[D72](https://github.com/ticoteam/runner-rattle/actions/runs/52344315495) and [D74](https://github.com/ticoteam/runner-rattle/actions/runs/52345441288) both rejected two thread-local destructor obligations for the flight recorder. [D76](https://github.com/ticoteam/runner-rattle/actions/runs/52348209480) replaces the thread-local values with explicit scheduler ownership. The shutdown guard removes the sender before joining the reader. No runner obligations were waived.

The pinned [standard library rule](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/BUILD.bazel) explicitly has unproved error, object, reference count and string properties. This includes Rc and Arc object counts. All runner claims remain conditional on the dependency assumptions. Routine CI seeds a Bazel disk cache from the standard library target before building any runner code. The five-round comparison uses independent caches.

## Reviewable obligations

The crate root uses Rattle's Rust dialect. Seven plain Rattle modules define 35 total functions at 28ceb1f. The [state machines](#state-machines-over-whole-histories) add three modules and 14 functions. The [D113 proof build](https://github.com/ticoteam/runner-rattle/actions/runs/52363385799/job/161961208702) checked the two delivery predicates. The [28ceb1f run](https://github.com/ticoteam/runner-rattle/actions/runs/52387324325) and [repeat with identical source and tests](https://github.com/ticoteam/runner-rattle/actions/runs/52388513331) passed the proof build including the task push reporting guard. The D76 build included twenty-nine. The [D96 test crate](https://github.com/ticoteam/runner-rattle/actions/runs/52355284847/job/161933451815) including the three additional functions passed its proof build step at 18:20:10 UTC. Application and runtime results are recorded separately. Each has a named proof attempt in [Lib.antt](../proofs/Lib.antt) against the complete record of needs generated for that function. The pin's [derivation documentation](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/proving/derivation/README.md#answers) describes how the tactic resolves those records. The core automation remains available for other generated goals. The named proofs use the crate name `runner` in both variants. The pinned [Bazel rule](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/proofs.bzl#L66) takes the prefix before a dot. Hence the optimized binary target is `runner.optimized`, with `optimized` as a build alias.

| Source and operation | Claim to check for all inputs | Independent exercise |
| --- | --- | --- |
| [Delivery](../src/delivery/bounds.rt) window | Clamp the requested window to 50,000 through 1,000,000 µs, exactly as in [specs](../specs/Lib.antt). | Boundary values include zero and the largest u64. |
| Private lane release | Require an exited worker, sealed journal and no retained private copy. | All eight Boolean combinations. |
| First stop | INT always forces a stop. TERM forces a stop only without configured drain. | Eight combinations including a synthetic shutdown without a signal. |
| Negotiated reporting | The current offer controls managed reporting. Standalone fixtures use admission state. | Eight combinations plus live desired transitions and byte-identical replay. |
| Delivery retry floor | Return the latest of now, retry deadline and pacing deadline. | All 729 triples drawn from nine representative values. |
| Replacement during first delivery | Hold a software update while the local result is saved, still open and has not yet been deferred after a delivery failure. | Eight Boolean combinations and an accelerated update across a deliberately lost reply. The filesystem, HTTP, timing and process restart remain outside the proof. |
| Delivery acknowledgement | Accept exactly the strictly advancing acknowledgements within the sent prefix. | Same triples, delayed ACK and crash-replay tests. The upper bound is a defensive restriction relative to the pinned reader. |
| [Lifecycle](../src/lifecycle/guards.rt) generation and lease extension | Accept only equal generations and never shorten a confirmed run window. | Stale updater, keeper and burst cases. |
| Retaining a stopped Codex process | A confirmed interrupted session may pass the time and ownership guard only strictly before both the lease and interruption deadlines and without lease loss. | 256 combinations plus supervised host checks. RPC matching is outside this predicate. |
| Shutdown deadline | The outer stop deadline applies only to a requested shutdown after 840,000 ms. The five-minute active-turn hand-back runs earlier. | Deterministic scheduler observations before, just short of, and exactly at the deadline. Timely return from a blocking OS operation remains outside this guard. |
| New claim | Creating a new claim requires room, no shutdown and no ongoing maintenance. Resolving a previously sent claim uses its existing key outside this guard. | All eight flag combinations plus the managed lost-response tests. |
| Renewal due | A registered, non-lost lease is due exactly when its renewal deadline has arrived. | Compose with retention over 200 combinations including pending results, equality and maximum time. |
| Idle claim wait | Work resets the ordinary polling delay to 250 ms. Idleness steps to 500, 1,000 and at most 2,000 ms. Event-driven backstop timing is separate. | Five idle transitions, reset and a maximum u64 sentinel. |
| Lease retention | An active attempt or a pending completion retains its registration. Only a finished attempt with no completion pending can retire. | All four cases, blocked completion, default interval and a [negative control](lifecycle.md). |
| Pre-start expiration | Fail on or after the safety deadline only when the attempt has neither started nor sent an unresolved start. | 100 flag and clock combinations, a zero-margin claim and disconnect during drain. |
| [Task push reporting](../src/turn/guards.rt) | Require the feature grant, an allocated host, a task and an eligible active turn together. | All 16 Boolean combinations plus [managed controls](../tests/worktrees/push_credits.py). Derivation of active state, Git histories, clocks and retry identity remain outside this predicate. |
| Fallback safety | A locally observed tool, reported tool or uncertain start each prevent repetition. | Eight Boolean combinations and a managed automatic fallback with and without a preceding tool. |
| Lifecycle control | Allow control exactly when none of lost lease, stop, closing or draining is set. | All 16 combinations. |
| Local cleanup | The scheduler may retain an existing cleanup plan only in the absence of a due refresh, assignment read, queued invalidation or unavailable configured stream. This does not establish that a path is safe to remove. | All 16 combinations and an interleaved reassignment, 503 and stream outage in the managed fixture. |
| Drain resumption | A started turn may be requeued only on its primary, without a side run or a displaced session. A stateless chat also requires a voice call. | All 32 Boolean combinations and the held-input regression in tests/drain_cap.py. Extracting the conditions from an attempt is outside this proof. |
| Input receipts | A lost lease or remote stop forbids an acknowledgement. Local draining or shutdown can still settle an observed read. | Boolean combinations and four managed Codex cutoff cases in `tests/cutoff.py`. The proof attempt covers the Boolean condition only. |
| [Providers](../src/providers/guards.rt) permission and stop | A selected option belongs to the current noninteractive request and is single use. A requested stop targets a running child that is not closing. | ACP and child-control fixtures. The Boolean guard alone cannot establish the origin of a request. |
| [Isolation](../src/isolation/limits.rt) restart, pool and elapsed time | Preserve codes through 125, otherwise return zero. Validate ordered endpoints within 10100–10163. Sleep requires a positive delay reached by the interval. | Synthetic policy, lease and idle cases. |
| [Admission](../src/engine/admission/rules.rt) grant | Grant age must be strictly less than both 30 seconds and the server reservation. | The unit case checks both sides of each limit. A loopback test waits behind active work. |
| Admission capacity | For a fresh place, both kinds of work require occupancy below the machine limit. An ordinary message must also fit the routine limit. | Counts at both boundaries, including zero and maximum u64. The managed test holds six claims. |
| Local memory gate | A new pre-start allocation is possible only before start, without a current or prepared provider and without an unresolved acknowledgement. | All 16 combinations plus the [pressure test](../tests/pressure.py). |
| Admission serialization | A cold start requires an expired synthetic login, no plan and no existing allocation. | All eight flag combinations and the 45-second ownership boundary. |
| Parked provider | Reuse requires no outstanding pause and no shutdown. | Parked Codex fixtures hold and release a goal confirmation. |
| [HTTP](../src/hub/wire/policy.rt) retry | Retry network status zero, HTTP 429 and 500 through 599 only. | Every integer status from 0 through 601. |

## State machines over whole histories

The table above is about single decisions. Four further specifications are state machines. Their theorems are inductions over an event list of any length in any order, including events that a correct server or user would not produce. At 927c03a the [proof-enabled test build and checked application build](https://github.com/ticoteam/runner-rattle/actions/runs/52429126019/job/162184230818) both passed. The table describes the models. The limits on mapping those results to runtime behavior are below.

| Model and proofs | Proved after any history | Code that takes the steps |
| --- | --- | --- |
| [Delivery](../specs/Delivery.antt), [proofs](../proofs/Delivery.antt) | `saved ≤ ack ≤ sent ≤ last`. Durable acknowledgements and row numbers never go back, even in a crash. A duplicate answer that is already on disk changes nothing. An unanswered upload keeps both numbers of its idempotency key through any appends, retries, checkpoints and crashes. The next journal record always passes the restart check. Seven size refusals reduce any upload of up to 100 rows to one row. | [cursor.rt](../src/delivery/cursor.rt) `reserve`, `readable` and `shrink`, and `accepts` in [bounds.rt](../src/delivery/bounds.rt) |
| [Lifecycle](../specs/Lifecycle.antt), [proofs](../proofs/Lifecycle.antt) | A session is never parked while its turn runs (Tico's `NeverParkWhileTurnStillRunning`). A waiting turn that lost its lease or was stopped never starts. One that a drain handed back starts only if the server confirms it. A claim starts at most once. A late release of an older generation never takes a session that was parked since. | All functions of [turn.rt](../src/lifecycle/turn.rt). The first property is also an invariant of the `Turn` type. |
| [Admission](../specs/Admission.antt), [proofs](../proofs/Admission.antt) | Occupied and freed seats add up to those taken, so the count cannot underflow. Occupancy exceeds the maximum by no more than the reservations that the server made itself. Unattended work never fills the seats kept for people, so a person's message still gets one. | `room`, `enter` and `leave` in [rules.rt](../src/engine/admission/rules.rt) |
| [Preserve](../specs/Preserve.antt), [proofs](../proofs/Preserve.antt) | A checkout is never moved with an open Git operation, an unresolved conflict, an edit, a kept ignored file or an unpublished and unreviewed commit. While a conflict is unresolved, no edits, commits, pushes, reviews or repeated releases get it moved. | `may_move` in [preserve.rt](../src/worktrees/preserve.rt), called by the linked checkout release |

Each function's `ensures exact` states its result in the terms of its model. The 14 functions added for this have no named entry in `Lib.antt`: the exported `default_tactic` has to answer their goals, and the build fails on any goal left open.

What the models leave out:

- The order in which Rust-dialect code calls these functions is read and tested, not proved. `Outbox` still holds its own fields, and SQLite recovery can acknowledge a prefix that the delivery model has no event for.
- The generation model is linked to code only through `guards::current`. The keeper's own counter and list are not proved to follow it.
- `enter` and `leave` only count. The ledger exists in the proofs, and that each worker enters and leaves once is not proved.
- Preserve assumes that `git::inspect` reports the checkout correctly and that nothing changes between that and the move.

## What remains outside the claims

The build has no application opt-out for proofs or added foreign axioms. Toolchain bootstrap, the trust assumptions of the prover and library, Rust-dialect panic paths, the semantic fidelity of the translation, scheduler fairness, lossless file persistence and network progress require separate evidence. These obligations cover small decision functions. They cannot establish that every caller supplies correct inputs. The Python supervisor, Linux subreaper and SQLite bridge are external. See [processes](processes.md) and [storage](state.md). EveryState checks the reference schedules and compares observations with the implementation. The broken schedules remain negative controls.

The [checked script](../ci/checked.sh) measures the proof build, debug build, unit and functional runs, optimized build and repeated functional run on a standard hosted Ubuntu x64 worker. Verify the actual job and revision before interpreting any measurements. To reproduce, push a reviewed change to a watched path on the trusted branch after the fixed-point cache has been published. The [comparison study](performance.md) additionally isolates caches between measurement phases.

## Additional adapter boundary for ACP

D27 adds an opt-in read-only query of a synthetic Antigravity step database. The supervisor accepts a generated state directory and session label. The bridge reads a bounded private file, deserializes it in memory and returns either a cursor or a limited list of step kinds and a final payload fragment. SQL, file validation, decoding, shell and Python execution remain outside the proof boundary. Rattle decides whether a particular turn should continue after a late 404 or report the final error. No provider installation is consulted.

### Delivery follow-up after the maintenance exercise

The two D113 predicates check the closed interval of allowed retry delays
and the decision to retire a client error after compatibility branches have
run. The latter requires a saved completion and a status in 400 through 499
other than 429. The deterministic exercise checks both states with all
codes 0 through 600 and the maximum unsigned value. The obligations exclude
JSON parsing, the milliseconds conversion, the storage write and actual
delivery timing. They were added separately from the timed worker edit.
