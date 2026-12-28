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
| finish, exit | A finished turn ends lease renewal. A process exit also retires the host. |
| shutdown | Close claims, allow a five minute grace for running turns, release parked processes. |

Every response gives `blocked`, `active`, `renew_due`, `draining`, `restart_ready`, `running` (updater), and `state`. With an attempt ID, inspect `started`, `lost`, `stopped`, `stop_reason` and `return_reason`.

## Split operations for replay

- `poll_begin` captures the updater reply and generation. `poll_end` applies it. A stale reply cannot undo a launch. A stale observation of an actual container change still holds claims.
- `endpoint` replaces the in-memory sidecar response. It accepts `state`, `to`, `start_code`, `unreadable` and `unsaved`. Passing the returned `hold` as input to a fresh machine simulates a restart. `defer_begin` and `defer_end` split the timeout path across the status write. Optional `alive`, `at_ms`, `not_before_ms`, `checkout_clean`, `before_start`, `launcher_repaired`, `lock`, `lock_cleared`, `disk_free` and `free_now` simulate observations about a delayed or failed update. No checkout or lock named in a response is modified.
- `interrupt` marks a provider acknowledgment. `turn_end` marks completion. `release` waits on an interrupted turn for up to 15 seconds of simulated time, returns a running turn to the caller for `stop_host`, or parks an ended turn. `settle` rechecks ownership. The two-step handoff allows the next attempt to take and return the same process before that second check. `finish` combines completion, release and settlement, then retires the worker.
- `acknowledged` preserves a start granted across a drain. `cannot_resume`, `burst`, `refused_burst_start`, `background` and `end_ran` change turn, burst and keeper eligibility. `recover` filters a supplied list of `attempts` to exclude live workers. The durable event and completion journal belongs to `delivery::Outbox`.

## Supervised loopback endpoints

The integrated runner can opt into update polling with `synthetic_updates: true`. The `updater_url` must be an HTTP loopback address on an unprivileged port. The hub supplies `version` and `features` on `GET /api/v2/runners/desired?kind=docker` or `kind=linux`. The fixture updater answers `GET /status` and accepts a single `version` field on `POST /update`. Docker HTTP 409 means a change is already in progress. The checkout variant uses the same fixture instead of executing an installer. No live updater is supported.

The first completed poll opens the claim gate if no update requires it to stay closed. The default interval is ten seconds. A fixture may request `update_poll_ms` down to 100 ms. Sidecar and hub requests are polled alongside other work. Heartbeats include `kind`, `release` and `update` after receiving a desired release response. A per-runner state directory stores `docker-update-hold.json` and checkout deferral records in `update-status.json`. The runner ignores further update launches after shutdown starts.

## Lease and wake scheduling

The supervised engine lazily starts a dedicated lease thread on the first grant. The worker has an independent loopback client and one outstanding request per grant. A registration number disambiguates repeated attempt IDs. Retirement removes a registration before a later reply can affect a new one. The event loop handles renewal when the worker cannot start or its reply channel disconnects. The default renewal interval is ten seconds. `synthetic_renew_ms` allows test intervals of 50 to 10,000 ms. The line-oriented lifecycle replay retains explicit clock events.

The pinned dialect provides [threads](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/src/lang/rust/thread.rt) and [channels](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/third_party/rust/std/src/lang/rust/sync/mpsc.rt). Reading their APIs establishes availability only. This worker has no timing or liveness proof.

`synthetic_events` opts into `GET /api/v2/runners/me/events` on the loopback hub. The stream decodes ordinary and chunked HTTP responses, consumes SSE events, records numeric IDs and resumes with both `after` and `Last-Event-ID`. Reconnects use bounded backoff. Notices coalesce by channel. Work targets named bots. Voice targets an attempt and a call. For the latter the reader uses a 3 second backstop while the server accepts voice hints and stream activity is recent, then the ordinary 400 ms interval. A changed server release clears the negotiated hint flags.

## Evidence and limits

The reference paths below are relative to the pinned Tico `runner-rs/src`. The centralized workflow invokes `tests/lifecycle/run.sh BINARY REFERENCE_ROOT` on a standard Ubuntu x64 GitHub runner. It runs the Python driver against the Rattle executable, writes only synthetic temporary JSONL and checks the upstream `formal/` files with EveryState 0.4.3. No reference runner code is loaded. The [initial diagnostic workflow](https://github.com/ticoteam/runner-rattle/actions/runs/52284665324) exercised the common Rust syntax through rustc. Its EveryState checks validate the diagnostic execution. The Rattle compiler and proof results remain separate.

| Reference | Behavior and tests in tests/lifecycle | Evidence status |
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
| keeper.rs | `sessions` covers background pin, stale owner, changed launch fingerprint, failed token clearing, lane exclusion, idle eviction and shutdown. | Passed rustc diagnostic, checked build pending |
| keeper.rs, follow.rs, drain.rs | `boundaries` covers an overlapping stale Docker poll, update wait during a main-branch check, repeated shutdown and update timers and both turn types at a custom deadline. Later `sessions` checks oldest-first disposal and the four-hour background limit. | [Hosted diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52294826736), checked build pending |
| lifecycle/guards.rt | Contracts specify generation equality, the exact later of two burst deadlines and permission to control only a live, unstopped turn outside shutdown and drain. The boolean guard test checks all 16 input combinations. These checks do not establish end-to-end concurrency safety. | Pending proof check |

The two TLA+ models have finite bounds. The observations cover the above schedules, with explicit interleavings at call boundaries. They do not prove real-time liveness, process-group cleanup, thread scheduling or behavior under an OS crash. Keeper handles, launch fingerprints, background probes and token clearing are simulated. Native launcher diagnostics, failed-checkout repair, service managers and actual update installation are outside these tests. No installation or real update is attempted.

The event transport supports HTTP/1.1 on the synthetic IPv4 loopback address. It accepts numeric cursors. Its spread is deterministic. It does not provide TLS, proxy behavior or an outage backoff shared across services. Hint routing alone does not implement a provider voice session, Git push refresh, screen control or login service. Those features need separate behavioral evidence.

## Development record

This worker started approximately 11:14 UTC on 2026-12-28. The first source implementation was ready around 11:20, the replay schedules around 11:22, the manifest reader around 11:26, and the initial service driver and integration cases around 11:34. The supervised update case followed around 11:46. Lease worker and SQLite side-job integration came around 11:56. Event subscriptions and local checkout fast-forwards followed by 12:07. The same worker began synthetic account handling around 12:08. All local operations were lightweight source reads and edits. The lead coordinated verification. The Rust dialect guide clarified that a module can use the plain Rattle dialect for its guard contracts. Early API uncertainty included module lookup, unsigned saturation and the lack of native process startup. The library exposes dialect channels through the Rust-specific import tree. Reading the plain library alone would miss timed receives. The service design uses polled HTTP calls so a slow background request cannot stall a turn's event loop. Per-worker tokens, cache split, cost, first Rattle compile and proof times remain unknown.

From about 12:21 through 12:49 UTC the same worker added synthetic registration and command cases, file publication, owner capacity and profile reload, and reviewed the heartbeat schema. The schema review revealed that unprobed MCP connections need an explicit unchecked value and the optional runner engine enum has no Rattle variant. Around 12:54 UTC the job fixtures added restartable admission during a drain, preserved completion identifiers and interrupted container recovery. All these milestones describe implementation time. The hosted results above and in [services](services.md) and [accounts](accounts.md) track verification.

Between 13:00 and 13:30 UTC this worker added supervised descendant cleanup cases, synthetic display and browser polling, placement refresh, assignment refresh, fake MCP status checks, and scoped rejection feedback. File intake gained a journal and a reader thread while the storage worker integrated the publication tables. Both the timing of actual compilation and the checked-build status depend on the lead's CI record.
