# Synthetic lifecycle

The runner accepts one JSON document per line with `--lifecycle`. Supply configuration in the root object and an `events` array. It returns `states` in event order. An empty `observe` event reads the initial state. Times are monotone integer milliseconds (`at_ms`) from an arbitrary origin. Omitting time leaves the clock in place. Every update endpoint and process handle here is simulated.

The in-process API is `lifecycle::Lifecycle::new(&config)`, followed by `machine.apply(&event)`. Each event names its `op`. Attempt operations also take a string `aid`.

| Operation | Fields and behavior |
| --- | --- |
| configuration | `capacity`, `release`, `desired`, `kind` (checkout by default, or docker), `pinned`, `runner_drain`, `planned_drain`, `drain_timeout_seconds`, `keep_limit` |
| heartbeat | Optional `desired`, `restart`, `capacity`, `runner_drain`, `planned_drain`, `burst_lease` and `sent_ms`. Polls the simulated updater. Burst leases use `confirmed_at_ms`, `run_seconds` and `draining`. |
| check | Check before claiming. Pass `pending_claim`, `job_hold` and the count of external `processes`. An unresolved claim, worker or held job delays launch. Read `blocked` and replay unanswered requests independently. |
| claim | Register a granted lease. Optional `lease_seconds`, `thread` and synthetic launch fingerprint `inputs`. |
| start | Test the start boundary. A draining computer returns waiting claims. |
| renew | Answer one due renewal with `sent_ms`, HTTP `status`, `lease_seconds`, `stop`, `stop_reason`. A network failure uses status zero. |
| tick | Advance the clock, observe due renewals and drain limits. |
| finish, exit | A process exit retires the host. A turn carrying `delivery_pending` continues to renew its lease until `delivered`. |
| shutdown | Close claims, allow a five minute grace for running turns, release parked processes. |

Every response gives `blocked`, `active`, `renew_due`, `draining`, `restart_ready`, `running` (updater), and `state`. With an attempt ID, inspect `started`, `lost`, `stopped`, `stop_reason` and `return_reason`.

## Split operations for replay

- `poll_begin` captures the updater reply and generation. `poll_end` applies it. A stale reply cannot undo a launch. A stale observation of an actual container change still holds claims.
- `endpoint` replaces the in-memory sidecar response. It accepts `state`, `to`, `start_code`, `unreadable` and `unsaved`. Passing the returned `hold` as input to a fresh machine simulates a restart. `defer_begin` and `defer_end` split the timeout path across the status write. Optional `alive`, `at_ms`, `not_before_ms`, `checkout_clean`, `before_start`, `launcher_repaired`, `lock`, `lock_cleared`, `disk_free` and `free_now` simulate observations about a delayed or failed update. No checkout or lock named in a response is modified.
- `interrupt` marks a provider acknowledgment. `turn_end` marks completion. `release` waits on an interrupted turn for up to 15 seconds of simulated time, returns a running turn to the caller for `stop_host`, or parks an ended turn. `settle` rechecks ownership. The two-step handoff allows the next attempt to take and return the same process before that second check. `finish` combines completion, release and settlement, then retires the worker.
- `acknowledged` preserves a start granted across a drain. `cannot_resume`, `burst`, `refused_burst_start`, `background` and `end_ran` change turn, burst and keeper eligibility. `recover` filters a supplied list of `attempts` to exclude live workers. The durable event and completion journal belongs to `delivery::Outbox`.

## Supervised loopback endpoints

The integrated runner can opt into update polling with `synthetic_updates: true`. The `updater_url` must be an HTTP loopback address on an unprivileged port. The hub supplies `version` and `features` on `GET /api/v2/runners/desired?kind=docker` or `kind=linux`. The fixture updater answers `GET /status` and accepts `version` on `POST /update`. An opted-in checkout also sends an inert `launch` description. Docker HTTP 409 means a change is already in progress. The checkout variant uses the same fixture instead of executing an installer. No live updater is supported.

The first completed poll opens the claim gate if no update requires it to stay closed. The default interval is ten seconds. A fixture may request `update_poll_ms` down to 100 ms. Sidecar and hub requests are polled alongside other work. Heartbeats include `kind`, `release` and `update` after receiving a desired release response. A per-runner state directory stores `docker-update-hold.json` and checkout deferral records in `update-status.json`. The runner ignores further update launches after shutdown starts.

## Lease and wake scheduling

The supervised engine lazily starts a dedicated lease thread on the first grant. The worker has an independent loopback client and one outstanding request per grant. A registration number disambiguates repeated attempt IDs. Retirement removes a registration before a later reply can affect a new one. The event loop handles renewal when the worker cannot start or its reply channel disconnects. The default renewal interval is ten seconds. `synthetic_renew_ms` allows test intervals of 50 to 10,000 ms. The line-oriented lifecycle replay retains explicit clock events.

The pinned dialect provides [threads](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/src/lang/rust/thread.rt) and [channels](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/third_party/rust/std/src/lang/rust/sync/mpsc.rt). Reading their APIs establishes availability only. This worker has no timing or liveness proof.

`synthetic_events` opts into `GET /api/v2/runners/me/events` on the loopback hub. The stream decodes ordinary and chunked HTTP responses, consumes SSE events, records numeric IDs and resumes with both `after` and `Last-Event-ID`. Reconnects use bounded backoff. Notices coalesce by channel. Work targets named bots. Voice targets an attempt and a call. For the latter the reader uses a 3 second backstop while the server accepts voice hints and stream activity is recent, then the ordinary 400 ms interval. A changed server release clears the negotiated hint flags.

The SSE reader classifies 90 seconds with no bytes as a timeout. It detects a cut before the declared content length or the final chunk trailer terminator. Only a fully ended response lasting at least four minutes can roll over immediately. Status 502, 503 and 504 enter the existing quick reconnect window after an active stream drops. Header and trailer limits are 16 KiB and 4 KiB. This local HTTP path has no TLS or HTTP/2 support.

## Evidence and limits

The reference paths below are relative to the pinned Tico `runner-rs/src`. The centralized workflow invokes `tests/lifecycle/run.sh BINARY REFERENCE_ROOT` on a standard Ubuntu x64 GitHub runner. It runs the Python driver against the Rattle executable, writes only synthetic temporary JSONL and checks the upstream `formal/` files with EveryState 0.4.3. No reference runner code is loaded. The [initial diagnostic workflow](https://github.com/ticoteam/runner-rattle/actions/runs/52284665324) exercised the common Rust syntax through rustc. Its EveryState checks validate the diagnostic execution. The Rattle compiler and proof results remain separate.

The table records early diagnostic results. See the [native model results](#checked-model-checkpoint) for subsequent checks.

| Reference | Behavior and tests in tests/lifecycle | Historical status during bootstrap |
| --- | --- | --- |
| hosts/codex/tests/fv_trace.rs, keeper.rs | `release_cases` drives handoff, lost-before-release, lost-after-park, lost-kept, turn-running, interrupt-ends and interrupt-timeout. Only interrupt-ends permits one hidden transition for the completion that arrives during the wait. | Passed rustc diagnostic, checked build pending |
| follow/tests/fv_trace.rs | `drain_cases` drives normal, decide-race and drain. The protected model must accept all three. The broken model must reject decide-race with code 20 at line 6. | Passed rustc diagnostic, checked build pending |
| Both upstream models and broken configs | `formal.py` checks both fixed configs and each broken invariant separately. Six promises must fail with code 12 and their own name. NeverParkWhileTurnStillRunning still holds on the old code. | Passed rustc diagnostic, checked build pending |
| follow.rs | `updates` covers version ordering, legacy 20 minute claim window, deferred target replacement, Docker restart hold reload, absent updater, 409, failure backoff and target reset. | Passed rustc diagnostic, checked build pending |
| follow.rs | `loopback.py` restarts the supervised runner for each kind. It checks durable holds through HTTP 409, a process restart, outage and wrong-target replies, then release after a matching verdict. A failed checkout launch delays retries across a restart. | [Hosted rustc diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52288957561), checked build pending |
| follow.rs | Later cases cover a malformed persisted hold until removal, fallback after stale status, six-hour cooldown, retry while idle, repaired launcher, observed disk and lock changes and shutdown. | [Hosted diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52291543735), checked build pending |
| drain.rs, lease.rs, drive.rs, runner.rs | `attempts` covers 10 second renewals, deadlines relative to send time, transient failures, permanent loss and salvage, quarantine, waiting/running/unresumable limits, burst cutoff and recovery ownership. | Passed rustc diagnostic, checked build pending |
| lease.rs | `stalled.py` blocks a supervisor call and requires three renewals including a transient refusal and a stop. A unit test injects an old reply after re-registration and disconnects the worker. | [Hosted diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52291543735), checked build pending |
| lease.rs | Later `attempts` cases check decimal lease durations and a retryable conflict. | [Hosted diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52293426788), checked build pending |
| events.rs | `events.py` checks heartbeat and importer wakes, disconnect and cursor resume. Unit cases exercise fragmented chunks, channel mapping, work and voice routing, and the quiet-stream fallback. | [Hosted diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52291543735), checked build pending |
| events.rs | `resumed_hints_and_staggered_channels` and `retry_and_turn_intervals` cover resuming one recent hint, a restored server, a reset, screen transitions, ordinary close versus a four-minute rollover, polling grace, and bounded reconnect and turn delays. | [Hosted tests passed](https://github.com/ticoteam/runner-rattle/actions/runs/52314672317/job/161793751028). Checked build pending. |
| events.rs | `stream_lengths_and_complete_chunk_boundaries` checks byte-at-a-time input, ambiguous lengths, trailers and server statuses. `quiet_or_cut_stream_cannot_roll_over` uses sockets with a modeled clock. | [D70 core passed](https://github.com/ticoteam/runner-rattle/actions/runs/52342899693/job/161890522776). These cases test completion classification, without matching specific transport library error strings. |
| keeper.rs | `sessions` covers background pin, stale owner, changed launch fingerprint, failed token clearing, lane exclusion, idle eviction and shutdown. | Passed rustc diagnostic, checked build pending |
| keeper.rs, follow.rs, drain.rs | `boundaries` covers an overlapping stale Docker poll, update wait during a main-branch check, repeated shutdown and update timers and both turn types at a custom deadline. Later `sessions` checks oldest-first disposal and the four-hour background limit. | [Hosted diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52294826736), checked build pending |
| lifecycle/guards.rt | Contracts specify generation equality, the exact later of two burst deadlines and permission to control only a live, unstopped turn outside shutdown and drain. The boolean guard test checks all 16 input combinations. These checks do not establish end-to-end concurrency safety. | Pending proof check |

The two TLA+ models have finite bounds. The observations cover the above schedules, with explicit interleavings at call boundaries. They do not prove real-time liveness, process-group cleanup, thread scheduling or behavior under an OS crash. Keeper handles, launch fingerprints, background probes and token clearing are simulated. Native launcher execution, failed-checkout repair, service managers and actual update installation are outside these tests. No installation or real update is attempted.

The event transport supports HTTP/1.1 on the synthetic IPv4 loopback address. It accepts numeric cursors. A clean resume re-asks recently consumed hints. A gap asks for work and a heartbeat immediately and schedules the other channels across five to thirty seconds. Jitter is deterministic per registration. A normal four-minute rollover reconnects immediately. A lost connection instead activates a five-to-fifteen-second grace period and bounded exponential retries. The transport does not provide TLS, proxy behavior or an outage backoff shared across services. Hint routing alone does not implement a provider voice session, Git push refresh, screen control or login service. Those features need separate behavioral evidence.

## Development record

This worker started approximately 11:14 UTC on 2026-12-28. The first source implementation was ready around 11:20, the replay schedules around 11:22, the manifest reader around 11:26, and the initial service driver and integration cases around 11:34. The supervised update case followed around 11:46. Lease worker and SQLite side-job integration came around 11:56. Event subscriptions and local checkout fast-forwards followed by 12:07. The same worker began synthetic account handling around 12:08. All local operations were lightweight source reads and edits. The lead coordinated verification. The Rust dialect guide clarified that a module can use the plain Rattle dialect for its guard contracts. Early API uncertainty included module lookup, unsigned saturation and the lack of native process startup. The library exposes dialect channels through the Rust-specific import tree. Reading the plain library alone would miss timed receives. The service design uses polled HTTP calls so a slow background request cannot stall a turn's event loop. Per-worker tokens, cache split, cost, first Rattle compile and proof times remain unknown.

From about 12:21 through 12:49 UTC the same worker added synthetic registration and command cases, file publication, owner capacity and profile reload, and reviewed the heartbeat schema. The schema review revealed that unprobed MCP connections need an explicit unchecked value and the optional runner engine enum has no Rattle variant. Around 12:54 UTC the job fixtures added restartable admission during a drain, preserved completion identifiers and interrupted container recovery. All these milestones describe implementation time. The hosted results above and in [services](services.md) and [accounts](accounts.md) track verification.

Between 13:00 and 13:30 UTC this worker added supervised descendant cleanup cases, synthetic display and browser polling, placement refresh, assignment refresh, fake MCP status checks, and scoped rejection feedback. File intake gained a journal and a reader thread while the storage worker integrated the publication tables. Both the timing of actual compilation and the checked-build status depend on the lead's CI record.

From 13:30 to 13:50 UTC the same worker extended personal checkout publication, operator sign-out recovery, runtime probes, model listings and negotiated usage windows. A [hosted test failure](https://github.com/ticoteam/runner-rattle/actions/runs/52306558049) showed that the stalled supervisor fixture still expected a structured frame after the provider path switched to encoded lines. The fixture now decodes either representation and requires that exactly one prompt crossed the pause. The [next diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52307426896) passed with that assertion and the original three-renewal check.

From 13:50 to 14:08 UTC the same worker added plan pagination, retry and restart behavior for synthetic rechecks, login-aware parked host selection and account status updates. A [hosted percentage case](https://github.com/ticoteam/runner-rattle/actions/runs/52308982526) caught a formatter that preserved a trailing zero. The revised formatter keeps at most two fractional digits and has separate checks for integral values and near-full limits. During active integration, [one hosted build](https://github.com/ticoteam/runner-rattle/actions/runs/52311421181) observed a call before the matching account method had been staged. Dedicated source and test files now move together.

From 14:08 to 14:44 UTC the same worker added coordinated synthetic login changes, MCP route labels, profile refresh reporting, staggered event reconnects and harness label management. Inspecting the pinned action relay showed that it keeps request IDs in memory. The synthetic restart case therefore has the loopback hub offer a pin again after a refused reply. Later account tests combine the capability offers and their effects on one runner and check registration changes during profile removal. These times cover implementation. The lead records the hosted verification results separately.

From 14:44 to 15:16 UTC this worker added shared source selection, daily harness label checks, package checksum and Git content checks for disposable cleanup, managed plan activation and cross-plan restart cases. D36 traced both a visible edit and a pre-existing edit hidden from porcelain output in different generated clones. A separate rejection case required a gateway model after Pi began interpreting gateway 401 codes only for that model family. The latest work also covers a loopback push while a private fetch result is held and separate disposable Antigravity format markers. Evidence and remaining limitations appear in [disk cleanup](disk.md), [services](services.md) and [accounts](accounts.md).

From 15:16 to 15:42 UTC this worker added per-attempt billing markers, a supervisor exit witness, payer checks and loopback browser and model state fixtures. D42 observed a successful child exit without a child EOF marker. D44 exercised per-bot browser labels. These fixtures use generated local state and do not operate an exit or deliver credentials. Per-agent token counts and cost remain unavailable.

From 15:42 to 16:10 UTC the same worker added interactive inbox rewrite fixtures, additional payer cases, browser scheduling, linked-worktree publication, restart cleanup of known markers, synthetic Antigravity connection verification and named profile checks. D52 exercised cleanup after abrupt termination with both intact and replaced files. The service and account notes distinguish the hosted diagnostic results from pending checks.

From 16:10 to 16:41 UTC the same worker added profile-specific launch and read checks, synthetic probe serialization, health reports, reserved publication keys and same-thread exit coordination. All timings are approximate UTC implementation times. Per-worker costs and token counts are unavailable.

From 16:41 to 17:14 UTC the same worker extended warm tool isolation, loopback and SSE framing tests, structured error responses and synthetic harness metadata. The harness work includes the public declaration reader, typed probe environment, search order and read-only receipts. Diagnostic results and pending cases appear separately in the account and service notes.

### Waiting for a parked child to exit

The [retirement tracker](../src/engine/retiring.rt) removes a handle from consideration on a stop request and holds new launches on that thread until the supervisor confirms every outstanding exit. This includes replacement on a change of launch inputs. Each poll checks the current set so a later stop can extend the wait. EOF alone does not release the thread. Lease, upload, interruption and unrelated thread work still progress. The [fixture](../tests/lifecycle/retiring.py) delays delivery of one real exit receipt and requires another bot to finish before releasing it. It also exercises a stop during the wait. A separate unit case covers out-of-order exits. [D64 core passed](https://github.com/ticoteam/runner-rattle/actions/runs/52339439363/job/161878663139). The delay is at the supervisor boundary. The tests do not simulate a kernel that cannot terminate the process.

An additional case gives the runner one synthetic turn label. A different bot needs the label held by an idle Pi process. The fixture holds its exit receipt for two renewals and requires the next process to launch only after that receipt, with the same label. This checks scheduler ownership. No operating system user is created or changed.

### Synthetic tool on a warm process

The [managed fixture](../tests/lifecycle/tool.py) enables `synthetic_tool_relay` and `synthetic_integrations.isolated` on its runner. Only a fake Pi attempt explicitly selecting `integrations.fixture_tool` can receive the generated local port and label. The same child keeps them through both turns. Requests during a turn cause the runner to construct a fixed probe for its existing loopback hub with a per-turn generation. While parked the listener returns 401. The test checks that a redirect, an unrecognized label, another path, a query and a different request body cannot reach an unintended endpoint. The callback carries no child-supplied headers, label or payload. Only a literal POST of `{}` is supported. Real tool credentials, upstream proxying, open streams, arbitrary request bodies and the full shared pool remain outside this exercise.

[D67 core passed](https://github.com/ticoteam/runner-rattle/actions/runs/52340992305/job/161883990247), including the single-label ownership and warm tool cases. [D69 core passed](https://github.com/ticoteam/runner-rattle/actions/runs/52342589909/job/161889506314) additional cases that cut a chunked response after a complete JSON object and hold eight partial requests on a sibling's listener. The first must return an error to the fake process. The second requires the other turn to complete while the eight calls are still open. The fixture uses one private listener per process and no shared HTTP/2 connection.

### Pending completion lease regression

At [the reference renewal incident](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/lease.rs#L1-L6) the last model output preceded acceptance. [Settlement](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/execute/turn.rs#L2297-L2382) waits for the completion operation before retiring renewal. The rewrite dropped a registration at host release. A distinct uploading phase now preserves it, including fallback to the ordinary scheduler if the renewal thread disconnects. A terminal outbox transition retires it. An attempt restored for upload alone does not acquire a new lease.

[Hosted diagnostic b827924](https://github.com/ticoteam/runner-rattle/actions/runs/52308040698/job/161771277599) exercised [an unaccepted completion](../tests/pending.py). The 250 ms case renewed after 191 ms with one POST. At the default ten-second interval, the hub held acceptance for 11.003 s, observed renewal after 9.959 s and accepted one result from two byte-identical POSTs with the same idempotency key. No renewal arrived for 10.400 s after sync. [Committed response loss](../tests/restart.py) remains separate.

[Negative control 9d63a1e](https://github.com/ticoteam/runner-rattle/actions/runs/52308298879) used a temporary checkout of b827924, restoring just the previous renewal lifetime and retaining the parked Codex changes. The process remained alive and SQLite stayed in uploading for 23.014 s. The hub saw three identical completion requests, no acceptance and **zero renewals** while held. The test exited 1 at the expected missing-renewal assertion. Neither control contributes to performance measurements or a checked proof.

### Renewal during preparation

[96e2dc5](https://github.com/ticoteam/runner-rattle/actions/runs/52309923019/job/161777668426) exercised two real supervisor stalls. After a 503, a successful renewal and a stop, the fourth renewal proved the stop response had reached the renewal thread. Each case produced one interrupted completion. Stalling at claim commit produced zero starts, while stalling at prompt delivery produced one. This uses a 75 ms synthetic interval.

[63874ec](https://github.com/ticoteam/runner-rattle/actions/runs/52310684140/job/161780223636) covered the [1.5 second grace](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/execute/start.rs#L514-L558) during a blocked claim receipt with a 250 ms synthetic renewal interval. Slow preparation released at 1.521 s, renewed six times and requested a fresh grant after 1.610 s. Fast preparation made no extra request. Refusal and stop both allowed local I/O to finish and prevented launch. A lease with no remaining safety margin failed before admission. This covers the real HTTP path and a synchronous I/O boundary. Contended Git locks and the full set of asynchronous preparation steps still need individual cases. Both runs used the diagnostic projection.

## Input receipts at local cutoff

[Hosted D41](https://github.com/ticoteam/runner-rattle/actions/runs/52324994932/job/161829078948) exercised the [pinned cutoff cases](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/execute/tests.rs#L5770-L5875) in the diagnostic executable. A supervised fake Codex accepted the steer during an active turn. The driver waited for the accepted RPC and a read-only SQLite observation of the steered phase before sending SIGINT followed by SIGTERM or expiring the burst window on a subsequent claim response. The provider recorded a late read only while answering turn/interrupt. The driver checked the phase journal, synced SQLite completion, hub completion and acknowledgement key.

| Cut | Read | Processes / starts / steers / interrupts | Input ACKs | Final input phase | Undelivered |
|---|---|---|---|---|---|
| Repeated stop | Never | 1 / 1 / 1 / 1 | 0 | carried | m-late |
| Repeated stop | During interrupt | 1 / 1 / 1 / 1 | 1 | acked | Absent |
| Expired drain | Never | 1 / 1 / 1 / 1 | 0 | carried | m-late |
| Expired drain | During interrupt | 1 / 1 / 1 / 1 | 1 | acked | Absent |

All four results were interrupted. The combined phase used 5.747 s wall, 0.514 s user and 0.182 s system CPU, averaging 0.121 cores. Maximum single-process RSS was 22,284 KiB. The fixture and waited children are included. Filesystem block counts were 0 in and 5,408 out with 4,689 voluntary and 14 involuntary context switches. The signal bridge, synthetic provider, hub and SQLite bridge are outside proof coverage. The separate lease-loss case still forbids an acknowledgement after ownership ends.

### Synthetic restart requests

The supervisor normally owns one run and will not launch another. In [the restart fixture](../tests/restart_request.py), the test process takes responsibility for the replacement and sets `synthetic_restart` on its first run. The scheduler keeps the first accepted request and sends its real UTC timestamp with the next heartbeat. The fixture refuses that field, requires the retry to preserve everything else and responds with restart false. The original request still stands. A replacement without an owner ignores a further restart request. Neither process changes an installed service. The lifecycle test uses modeled time for the old twenty-minute claim window and immediate modern drain. These cases do not test an actual system service manager.

D81 extends simulated update status. The synthetic sidecar can return a complete checkout comparison over the existing status route. The follower checks it asynchronously with no target release, by default every ten minutes, configurable with checkout_poll_ms. It wakes a heartbeat at completion and holds restart while the comparison owns the checkout. Generated recovery observations, entry-marks in the test state directory, runner_entry and commit supply status. The hub must request entry and commit. The replay output includes update_error. No update process, remote Git fetch, repair, rollback, revision adoption or system service runs. The comparison uses a ten-second HTTP timeout.

### Registration lifetime and stop signals

D84 supersedes the D41 interpretation of the first SIGINT. The process
adapter reports the first signal and whether it repeated. The scheduler
interrupts on INT and on ordinary TERM. The development settings
`kind: docker` and `stop_drain: true` stand in for the two upstream
environment switches. Either starts a drain on TERM until another INT
or TERM arrives or the drain ends. The managed cutoff test crosses six
sequences with both read timings and checks the hub and SQLite.

The registration guard unlocks on release. Its unit test retains the
same file with another owner through reacquisition, modeling inherited
file lifetime without forking. The sizing test checks flock contention
in both directions against a real managed process.

### Reporting while a turn runs

With the synthetic follower enabled, a successful desired poll replaces
the feature set for structured failure and reset reporting. A 503 retains
the previous set. The worker captures the provider's structured fields
and filters once immediately before durable completion. The outbox then
reuses the same body across feature changes. Without the follower the
standalone claim configuration remains available. Other feature decisions
taken at admission have not all been moved to this boundary.

The reporting test holds a synthetic limited Codex turn through successive
desired requests, exercises both transitions with and without transient
errors, and withholds completion acceptance until a retry. The HTTP
comparison is byte-for-byte. The SQLite assertion removes only the two
internal fields suppressed on the wire.

### Simulated checkout launcher

D99 adds `tests/lifecycle/launch.py` for follow.rs lines 2149, 2265, 2318,
2350 and 2365. The checkout option `update_launcher` supplies fixture values
for `root`, `python`, `started`, `owned_roots`, `uid` and `env`. A loopback
sidecar receives argument and environment descriptions and returns invented
command results. The tests read literal parser declarations from the pinned
updater's syntax tree and check manager selection, per-attempt unit names,
an explicit bus, fallback only after a safe KillMode response, and bounded
diagnostics in a disposable update log. Pending hosted verification.

Neither the updater nor a service manager runs. The tests do not exercise the
process lock probe, parser selection between checkouts, detached process
survival or real repair.

### Checked model checkpoint

[5b4aea1](https://github.com/ticoteam/runner-rattle/actions/runs/52350396187/job/161916685087)
ran both checked application variants through the seven CodexReleaseHost
and three RunnerUpdateDrain schedules. All ten fixed schedules returned
zero. Six broken invariant checks returned 12 and the broken decide-race
schedule returned 20. NeverParkWhileTurnStillRunning also holds under the
broken configuration and returned zero as expected. These finite model
checks are separate from compilation proofs and synthetic process tests.

The [28ceb1f](https://github.com/ticoteam/runner-rattle/actions/runs/52387324325/job/162043244797)
and [e733fb8](https://github.com/ticoteam/runner-rattle/actions/runs/52389704934/job/162051259189)
checks repeated these results in both modes. The [pinned pre-fix model](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/formal/CodexReleaseHost.tla#L47-L48)
already waits for the turn to finish. [Park1](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/formal/CodexReleaseHost.tla#L85-L95)
requires `turn1 = "ended"` before consulting `ApplyFixes`. The zero exit
therefore checks a preserved property. The [test](../tests/lifecycle/formal.py)
isolates each invariant with TypeOK. Under the pre-fix ownership race,
`NoKillOfActiveAttempt2`, `NoEvictForeignSession` and
`NoParkedProcessKilled` each fail by name. These three counterexamples
cover ownership transfer. Neither configuration removes the turn-running
guard, so this experiment does not test detection of its removal.

### Stop while handing off a process

[D120 race fixtures](../tests/lifecycle/claude_race.py) synchronize the fake supervisor with two stop renewals during the quiet check, during session persistence and at a compaction restart. Run the controls alongside the existing settled Codex stop and warm Claude cases. Before the completion is sealed the worker checks queued renewals again. A new stop at this point changes the outcome to interrupted. A later stop observed at keeper registration retires the process without changing the already durable bytes. There is no atomic transaction between the hub, local journal and child exit. The restart case measures prompt order and the session change only.

### Codex cleanup before delivery

An ordinary started Codex worker that cannot park closes its input and revokes its label before sealing the completion. The cleanup clock starts here. Every two seconds the engine escalates against the owned child. On the first scheduler observation at or after six seconds, a still missing receipt yields one timeout diagnostic. A reported wait error without an exit produces a distinct incomplete-cleanup diagnostic. Neither claims a count of remaining processes. The independent lease and pending uploads can progress throughout.

A timeout permits reporting. Only the child exit receipt releases ownership. A real exit on the deadline poll takes precedence. A parked process, transferred voice work and lease loss follow separate paths. A checkout whose files need memory, notes or watch settlement still needs the child to exit before touching those files, even after the diagnostic. A permanently absent real exit can hold that workspace and delay shutdown. The external supervisor retries OS wait errors and preserves its live entry. The OS and Python wait semantics are outside the proof target.

### Waiting for a managed Codex exit

The interrupted closed-output harness now checks a normal receipt, a receipt held beyond six seconds and a synthetic wait failure. The fake process really exits and its helper is collected before the test withholds the receipt or injects the wait error. The last two cases require a single cleanup diagnostic before completion without claiming a count of leftover processes. Lease renewals continue, and another attempt on the same thread must wait for the real receipt. This exercises the supervisor protocol. A kernel wait failure and incomplete cleanup on voice turns remain unverified.
