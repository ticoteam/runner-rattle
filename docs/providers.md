# Provider boundary

The runner's `--provider` entry point owns one isolated host for the life of its stdin. Send one JSON object per line. Each reply is a single JSON array of actions in order, including an empty array if the frame was ignored. This boundary lets a process supervisor execute the actions and return a child frame without a process library in Rattle. Use only fake children and a disposable work directory.

| Request op | Additional fields |
| --- | --- |
| open | `provider` (codex, claude, antigravity or pi), optional `session_id`, `cwd`, `model`, `effort`, `home`, `keep` for warm Claude reuse. Supply a fresh synthetic UUID in `thread_id` when starting a Pi session. |
| prepare | allocate the cold host after the first admission check, optional monotonic `elapsed_ms` |
| prepare_thread | select the provisional thread after the second admission check, optional monotonic `elapsed_ms` |
| turn | `prompt`, optional `uuid`, `effort` |
| in | `frame` from stdout or `line` for non-JSON output, optional monotonic `elapsed_ms` |
| tick | monotonic `elapsed_ms` for a retry deadline |
| exit | integer `code` and optional `stderr` |
| steer | `prompt`, optional `uuid` |
| interrupt | optional `uuid` |
| timeout | interrupt grace expired, terminate process |
| background | Claude `tool_use_id`, optional `uuid` |
| close | end the session |

The supervised admission path sends `open`, `prepare`, then `prepare_thread`. Codex initializes a process before selecting a thread. A thread request that arrives during initialization waits for its reply. Claude, Pi and Antigravity reserve a local ID and defer allocation until the turn. The engine polls `Host::prepared_id` and reports `Host::allocated` when seeking a reservation. Only `turn` authorizes the prompt, goal or compaction. Replayed single turns and switches under an existing acknowledgment can still use `open` followed by `turn`. For a warm second turn send only `turn`. Use a separate host per allocation and wait for the old child's exit before restarting.

Use optional `turn_number` on `in`, `exit`, `timeout` and `tick` to reject callbacks belonging to a different turn. Numbering begins at 1. A negotiated Codex turn rejects mismatched root thread IDs, stale turn IDs and duplicate RPC replies. Claude checks a supplied session ID on warm turns. Antigravity checks its pending RPC ID. Pi's generic end-of-turn signal needs a supervisor-supplied generation for disambiguation. Supplying `redact_values` on open masks matching synthetic grants in outgoing event content. The filter works on individual frames and cannot join strings split across deltas.

| Action op | Payload |
| --- | --- |
| spawn | `provider` and `args` (array of CLI arguments without executable). Resolve to a fixed fake via an allowlist. |
| out | `frame` to serialize as one line to the child's stdin |
| event | `frame` to deliver to the runner |
| close | close the child's stdin |
| signal | `signal` set to TERM |
| error | `error` describing an invalid state transition. No provider frame sent for this request. |

## Coverage and evidence

All times UTC on 2026-12-28. The provider worker began at approximately 11:14. At 11:16 the guide confirmed that the standard library lacks process startup support. I separated protocol state and decisions from the synthetic child supervisor. At 11:17 I chose `src/providers.rt` as the root because the dialect's module search docs omitted `mod.rt`. At 11:23 all four protocol implementations were in place. At 11:25 the replay driver and candidate contracts were ready. No local compilation or test execution. Worker-specific token counts, cache split and cost are unknown.

Run `python3 tests/providers/replay.py BINARY reference/runner-rs/tests/fixtures` in the trusted CI job. Use the public Tico revision pinned by COMPARISON.md for the data checkout. The fake sends the fixture's provider input frames and reads the runner's actions over pipes in a temporary directory. No live CLI runs. It compares all provider writes in order, process counts, close counts, signals and the ordered event arrays for each turn. The test uses the recorded cwd as an inert protocol input, keeping the literal comparison of Codex turn/start.cwd. It masks the other fields described in REPLAY.md and applies the special event filters in the pinned hosts/replay.rs. Older shared snapshots get the same recovery and warm-state additions as the Rust fixture tests. The ACP quota case injects a simulated epoch and checks the one-hour reset.

| Reference | Implementation | Checks | Status |
| --- | --- | --- | --- |
| hosts/codex.rs, codex_limits | codex.rt, usage.rt | auth-rejected, limit-notice, turn, quota, tools, warm interrupt | 6 diagnostic passes |
| hosts/claude.rs, claude/process | claude.rt, usage.rt | turn, auth-expired, compaction, fallback-replay, interrupt-mid-tool, both steers, subagent, five older cases and warm interrupt | 14 diagnostic passes |
| hosts/antigravity.rs, acp.rs | acp.rt | junk, quota, question, turn, warm interrupt | 5 diagnostic passes |
| hosts/pi.rs | pi.rt | turn, error, warm effort change and interrupt | 3 diagnostic passes |
| process close and permission guards | guards.rt | `can_stop` and `selectable` postconditions | Proofs pending |

[Diagnostic run 52285139962](https://github.com/ticoteam/runner-rattle/actions/runs/52285139962) exercised all 28 cases using the Rust syntax subset. A checked Rattle verdict remains outstanding. Each warm case sends two turns on one process, interrupts the second, fires the fallback timer twice, and checks for a single termination request. The driver does not test OS-level signal delivery or scheduling. It prints only case names and mismatch locations. The pinned fixtures and licenses remain in the separate read-only checkout.

At 11:41 UTC I added stale response and event masking checks to the existing warm cases. [Diagnostic run 52287855678](https://github.com/ticoteam/runner-rattle/actions/runs/52287855678) passed the first eight supervised jobs. Run `python3 tests/providers/children.py BINARY` from the project root in the designated CI job. The test writes four disposable Python CLI doubles in an isolated root. Each fake validates startup arguments, ordered JSON input and saved session identity on cold restart. The loopback hub checks emitted text, ordered journal sequence numbers, token totals and completion. All provider IO uses real process pipes.

From 11:44 to 11:49 UTC I added four replay cases for Codex capacity, quota, the ten-minute retry budget and recovery. A subsequent notice can update the failure details without extending a retry run. Model output ends that run. The clock is synthetic in the replay driver. Seven supervisor jobs exercise input delivery on all four providers, including duplicate input rows, a 404 acknowledgement, one retry after 503, and Codex receipt, interruption, refusal and carry. [Diagnostic run 52288797335](https://github.com/ticoteam/runner-rattle/actions/runs/52288797335) passed all 15 jobs. See [input delivery](turn.md#input-delivery).

At 11:51 UTC I added cases for Antigravity's versioned steer support, reversed prompt responses, summed usage and duplicate replies. The Pi tests now cover a correlated steer receipt, queue drain before abort, a two-second timeout, compaction and continuing an unread queue. [Diagnostic run 52288957561](https://github.com/ticoteam/runner-rattle/actions/runs/52288957561) passed provider replay. At 11:57 I added two more host tests for Codex and Claude native goals, including the task prompt order, control fallback, token increments after a repeated counter or reset and lifecycle events. The supervisor gained two goal scenarios.

At 12:22 UTC I added five Codex compaction replays. The host waits for both the acknowledgement and completed work. The tests cover an early notification, a context compaction item, an interruption, a synthetic deadline and process death. [Diagnostic run 52294077479](https://github.com/ticoteam/runner-rattle/actions/runs/52294077479) passed these cases and the earlier provider tests.

At 12:30 UTC I added `tests/providers/restart.py`. It seeds synthetic SQLite sessions and checks supervised interactions for a transient resume failure, a repeated refusal, a missing thread, Codex, Claude and Pi compaction, failed compaction, an unavailable replacement and a required continuation whose provider no longer has the original thread. The previous mapping remains until the next thread is confirmed. These tests use fixed reason labels. Only the named failure classes and tested protocol orders are covered.

[Diagnostic run 52295419735](https://github.com/ticoteam/runner-rattle/actions/runs/52295419735) passed the nine session recovery cases. At 12:36 UTC I added Codex context negotiation to `providers/context.rt` and the supervised prompt tests described in [turn.md](turn.md). Four direct replays cover unversioned, 0.170, 0.171 and 1.0 servers. Ordered application entries preserve every byte across UTF-8 splits at the 4000-byte limit.

The file `ci/mappings/providers.json` associates selected pinned reference tests with reviewed substitute scenarios. Each entry describes partial coverage. Direct replays check host-level behavior. A match to a replay alone leaves the corresponding engine integration open.

### Permissions, usage and capability negotiation

From 12:37 through 12:41 UTC I added the following cases.

* `claude_meter` uses synthetic `totalCostUSD` and `modelUsage` counts. For a resumed or forked session, `synthetic_cost_state` supplies the starting snapshot. Missing or decreasing counts leave the price unknown. Unsettled stream usage survives a result without usage. An incomplete hourly cache split is suppressed. The fixture never reads a real transcript.
* `permissions` checks client RPC IDs, missing required fields, unsupported requests, disabled commands and user choices. Codex permits only a synthetic form for `fixture_demo` when `fixture_elicitation` is enabled. The active thread and turn must match. URLs, metadata, defaults that cannot be resolved, and persistent choices are refused. This is narrower than the pinned host. ACP selects a single-use option only for the active prompt. Questions, persistent-only choices, and requests after the prompt ended are cancelled.
* `acp_config` checks the resume and load capability paths. A resume that returned no configuration options must confirm the requested model and thinking level when the fixture supplied them. A refused setting, a missing capability, a mismatched model or absent confirmation ends that fake process without prompting. A new session identifier is saved after the first tool call, message output or successful completion.
* The supervised Codex and ACP fixtures in `children.py` wait for matching replies before continuing. This exercises actual stdin and stdout with disposable Python children.

At 12:43 UTC I added separate child-thread deadlines to Codex. A timeout interrupts only the child, preserves the parent's active turn and cannot fire twice for the same notice. New resume checks also reject a changed Codex or ACP thread before prompting. The Pi cases verify dialog cancellation, noninteractive notifications, handled commands, empty errors and classification of eleven structured gateway codes.

[Diagnostic run 52296820869](https://github.com/ticoteam/runner-rattle/actions/runs/52296820869) exposed two mistakes. I had used a previous Claude process's last cost as if it were a confirmed saved balance. That added a token event to a cold compaction replay. A page test also incorrectly expected the reference block of an ordinary prompt to omit page data. I changed the cold-process behavior and corrected the test against the pinned contract. [Diagnostic run 52297611277](https://github.com/ticoteam/runner-rattle/actions/runs/52297611277) passed those checks and the continuation mismatch case. Other areas of the same workflow can fail independently.

At 12:47 UTC I aligned completion usage with `contracts/runner/requests.json`. The internal event has an inclusive input count. The completion reports cached tokens separately, and subtracts writes only when the hub advertises `usage_cache_writes`. The one-hour split requires support and a known split across every contributing request with writes. Per-request tuples are capped at 2000. The fourth element requires `usage_request_main`. Counts and strings use contract limits. The supervised jobs validate the provider's completion keys, types, enums and allowed nulls in `tests/providers/wire.py`. Thread IDs and error text are checked through the disposable local journal.

At 12:55 UTC I added per-provider usage segments. A failed provider's charged segment is preserved through a switch. The next provider's report gives its own model, runtime, harness, billing class, effort and verified synthetic profile. Only charged segments count toward the limit of two. The totals sum the input, cached and output counters. Request tuples belong to their segment. The selected account is resolved once per attempt from synthetic fixtures. A synthetic runtime-specific plan overrides the selected account for that runtime. The nine jobs in `tests/providers/side.py` check this on a Codex-to-Pi handoff with one start per attempt. No real account or plan is read.

[Diagnostic run 52298611040](https://github.com/ticoteam/runner-rattle/actions/runs/52298611040) exposed two test assumptions about event delivery. A successful adapter termination ends a turn and the hub receives a separate completion. An acknowledged interruption also produces an `interruption_complete` diagnostic. The last failure after five busy waits is a sixth error event. At 12:57 UTC I separated the exact hub sequence checks in `children.py` and `capacity.py` from the internal terminal events in `replay.py`. The hub tests now validate event kinds, sequence numbers, start receipts, completion fields and provider-specific enums and nullability.

[Diagnostic run 52299881107](https://github.com/ticoteam/runner-rattle/actions/runs/52299881107) passed the supervised child and capacity cases. At 13:03 UTC I added typed failures, 17 synthetic Claude replays, and five supervised profile or quota cases. A structured 413 takes precedence over quota wording, a 529 identifies capacity, and a bounded reset interval can come from either the result or its error collection. Provider failure summaries and reset timestamps have independent feature gates. The tests reject a missing or signed-out profile and an explicitly requested profile that cannot run on the selected provider.

At 13:08 UTC I split cold preparation into two operations. The synthetic provider tests exercise both initialization orderings, a refused or mismatched resume, application exit, the 60-second setup timeout, a held thread, goals, skills, compaction and an archived thread. A provider's response to thread creation is provisional until the first accepted turn has begun. No prompt may be written while preparing. A production lookup of provider plans and forks on model-route changes remains outside this implementation.

At 13:11 UTC I changed supervised Antigravity storage to use a private local receipt under `acp-threads`. The local ID remains the task's thread reference. A provider conversation is recorded at first work or successful completion, and the next process reads the receipt to resume the conversation. The supervised test checks identity across processes and the 0700 directory and 0600 file modes. Host tests cover absent, malformed and linked files, a refused prompt and confirmed work followed by refusal. A failed write ends the turn. An incomplete receipt is rejected on a subsequent load. Replacement after transcript rejection and history reconstruction from older formats remain incomplete.

The coordinator reported a clean hosted diagnostic at `8c20ea7` with the new admission path. The later ACP mapping and transcript tests still need their own hosted result. At 13:15 UTC I added cases for managed Codex policy refusals, an unaccepted transcript, and a Claude session missing before any work. A managed setting reports the setting and short type only. Provider argument data is discarded. A resumed transcript refused after the prompt ends that attempt. The following turn receives a fresh session and handoff. A missing Claude transcript with a nonzero child exit can restart under the same ID. Its synthetic follow-ups are replayed after the full prompt without repeating their input acknowledgments. A required continuation cannot take that path.

At 13:17 UTC I added four supervised refusal cases to `side.py`. A pre-start 401 has no acknowledged start. A managed policy failure on a fallback preserves the spent primary login's limit. Another case leaves a third provider available after two segments have already charged tokens. The fixture records every launched provider to detect an unwanted third invocation.

[Diagnostic run 52303162760](https://github.com/ticoteam/runner-rattle/actions/runs/52303162760) passed the ACP receipt and session recovery cases on `43c8758`. These checks exercise the shared Rust syntax subset. They give no evidence of a native checked Rattle build.

At 13:26 UTC I traced `execute.rs:288–346`, `execute/turn.rs:495–515,748–798` and `hosts/mod.rs:1464–1472,1547–1549`. The local journal is updated before a changed confirmation is sent to the loopback hub. A failed advisory update does not lose that receipt. The next attempt can name the saved thread. A release job can keep a first thread, and a one-off job leaves its existing conversation alone. Only Claude uses native fork arguments.

| Synthetic case in `tests/providers/threads.py` | Assertions |
| --- | --- |
| changed, decline, afterdecline | Exact order of start, changed confirmation and completion, the idempotency key, ignored late confirmation, failed update, next resume |
| same, silent | Suppress duplicate or absent confirmation |
| freshfirst, freshonce, forkfirst, forkonce, nofork | Preserve existing receipt, persist the first, inspect Claude arguments, start fresh on Pi |
| replace, unconfirmed | Name the old ID until Codex confirms its replacement, preserve it after refusal |
| review, compact | Send only the native request on a command turn, including with automatic compaction configured |
| unsupported, supported, managed | Fall back to a plain task prompt on declined goal setup, retry the objective on a later turn, suppress any second start after policy rejection |

At 13:32 UTC I changed the native command and goal paths after reading `execute.rs:890–966`, `hosts/native.rs`, `hosts/codex.rs:2498–2535,2675–2721` and `drive.rs:580–611`. An explicit compact command ends on RPC acceptance. Automatic pre-turn compaction still waits for the completion event. A refused task goal setup can send the plain prompt, including when a model limitation caused the refusal. To avoid resending work, this implementation limits the fallback to rejection of the goal setup RPC before prompt delivery. The pinned launcher also catches errors in the following turn start. `native_controls` covers twelve protocol cases. `goal_clear` covers asynchronous verification of an unversioned clear, superseding updates, absent and changed objectives, failures, interruption and timeout.

At 13:36 UTC I changed Claude steering to send background requests for root foreground agents in ID order before the follow-up. Four synthetic orderings in `claude_steer` verify that the call stays open until its notification, including when a task ID is the only link. The diagnostic capture retains a failed task's scrubbed summary without retaining its prompt. Four `claude_held` cases cover ambient and already awaited tasks, a held result, and a later answer produced during the hold.

The four `claude_goal_log` cases use opt-in `synthetic_goal_log` in a disposable supervised host. Only the fixed `fixture-goal-<thread>.ndjson` path in its private state root is read. Each poll consumes up to 256 KiB, ignores sidechain entries and discards overlong lines. It waits for complete lines, ignores existing records, and resets its offset on truncation. A final poll on exit is bounded too, so a large backlog can outlast the synthetic turn. This establishes no support for reading an installed CLI's transcripts.

At 13:37 UTC the coordinator reported two failures in hosted diagnostic job `161762724496`. Two recorded Claude streams repeat identical initializations. I had suppressed those along with conflicting IDs. Both identical confirmation events must be visible at the host boundary, while only the first confirmation can trigger a changed-thread post. The Pi no-fork fixture omitted the success reply for its prompt. I added that reply so the fake confirms that it accepted the session before ending its turn.

Hosted diagnostic job `161766277340` passed 47 unit tests and the replay corpus. The first new supervised Codex replacement test stopped before preparation. Its fake looked for a JSON-RPC request ID on the unnumbered `initialized` notification. At 13:40 UTC I corrected the fake. The failure exposed an important difference between acknowledgment and notification in the scripted provider.

At 13:42 UTC I added the job-scoped source handoff from `source_resume.rs` and `execute/turn.rs:1533–1638`. With both negotiated features and a valid synthetic job ID, an acknowledged fallback prepares a provisional thread and posts `source_pending` before its first prompt. The worker saves a confirmed thread under the job key independently of the primary and model-specific task keys. A failed confirmation gets one final attempt with the same idempotency key. An incoming source continuation selects the recorded provider, disables further fallback, and requires the same login label, clear epoch, job scope and saved thread.

`tests/providers/source.py` covers quota, capacity, a rejected pending reservation, failed source confirmation, and a second supervisor process with two successful resumes and three held continuations. The fixture uses neither a live account nor an actual linked worktree. Personal workspace handoff, drain-driven source transfer and crash timing between handoff and local commit remain unverified. A missing or malformed source is held for review when a continuation is required.

At 13:46 UTC I added `tests/providers/park.py`. A parked Codex process that starts a new turn on an active goal receives a pause before the matching interrupt. The next owner waits for the pause to settle. The five replay cases cover a start before release, a pause acknowledgment, refusal, the five-second timeout and an already paused goal. A supervised two-attempt test holds that acknowledgment until the loopback hub admits the next owner. It checks one child launch, suppression of parked output and the order of the second prompt. [Hosted diagnostic run 52307426896](https://github.com/ticoteam/runner-rattle/actions/runs/52307426896) passed on `c0786bb` before the next round of receipt changes.

At 13:53 UTC I separated eligibility to steer a running provider from evidence that the provider took a prompt. A failed run may report notes after a positive frame. A queued write or a rejection alone supplies no receipt. The report is based on the transmitted text, including any compaction refresh. Cache digests remain restricted to completed, uncompacted turns. A Claude replacement under its prior ID receives full context again on the next turn. The synthetic checks in `prompts.py` cover refusal before and after acceptance, exit before a response, missing-session replacement, replay of the bot's own later messages, a command between a failure and a retry, and redelivery of instructions. This conservative receipt rule can omit notes for a child that read its input and exited silently.

At 13:57 UTC I added `src/engine/material/gateway.rt`. The virtual relay age at claim plus elapsed time must stay below 24 hours less 90 seconds across fallback. The fixture can move only its relative clock using `synthetic_gateway_age_ms` and `synthetic_gateway_fallback_elapsed_ms`. The check also respects a shorter requested limit. The existing synthetic integration can opt into the same check. It does not require any network connection or key. The clock starts at admission for this experiment, while the reference starts at relay issuance.

The new `threads.py` cases observe the expiry diagnostic, zero child launches and absence of a start acknowledgment. They also exercise a named Pi model on a held login, one successful fallback, no eligible fallback, managed policy refusal and five server refusals of the same start body. The latter must stay interrupted without indicating a spent login. These are partial mappings of `execute/tests.rs:984,2243,2248,2253,5364` and `gateway_relay.rs:912`.

### Remaining gaps

The host only models synthetic settings. Unverified areas include version-dependent switches, live identity and credential handling, MCP grant rotation, dynamic model catalogs and gateway configuration, process isolation and transcript fingerprint checks, full crash cleanup, resource limits, recovery classification for complex shell syntax, compaction race ordering and stale RPCs lacking IDs. Request usage covers replayed cache reporting. Loading real prior balances, reconciling interleaved subagent requests and the third-provider stop under a live failure remain open. Auth and quota handling cover selected structured errors, with incomplete retry, reset and capacity heuristics. The supervisor must prevent stale children from feeding a newer allocation. The guard contracts alone do not establish overall protocol safety or liveness.
