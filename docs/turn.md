# Turn preparation and continuity

The provider worker implemented this area from 11:25 to 11:31 UTC on 2026-12-28. [Diagnostic run 52286288644](https://github.com/ticoteam/runner-rattle/actions/runs/52286288644) passed the turn checks on the common Rust syntax subset. Native Rattle verification remains open. Reproduce with `python3 tests/turn/check.py BINARY reference/runner-rs/src/testdata` on the trusted worker.

| Reference area | Implementation | Checked examples |
| --- | --- | --- |
| prompt.rs, testdata/prompt-a1 to a4 | turn/context.rt and turn/labels.rt | Exact personal assistant with voice, attachments and deferred work, Bot Ops task with goal and checkpoint, onboarding with missing cursor, command bypass |
| execute/conversation.rs | turn.rt and turn/sessions.rt | Public and private root keys, private tasks, reply parent, late follow-up |
| continuity.rs, execute/turn.rs | turn/sessions.rt | Process restart, account and runtime separation, session clearing and stale writes, disposable and side sessions |
| fallback.rs | turn.rt and turn/context.rt | Explicit and default choices, blocked repeats, work with tools already run, bounded history and restricted audiences |

The `--turn` line protocol accepts `op` and an `attempt`. Operations are `key`, `session`, `remember`, `prompt`, `fallback`, `input` and `parent`. Session operations also take a private scratch `directory` and saves take a `session_id`. The local file contains scope identifiers, epochs, fences and confirmed session ids. Its owner locks the file during each operation. An unfinished final row is removed on a successful write. A malformed committed row prevents reuse. The old service's state directory is never opened or migrated.

Supply `names`, `after`, `resumed` and optional `seen_notes` on the synthetic claim. Fallback takes `failure` alongside the attempt. The local test hub supplies readiness using `fallback_models[].ready`, `ready_runtimes` or `gateway_ready`. The eligibility check consumes `tools_ran` and `uncertain_start` from the caller. Claiming another provider after ambiguous execution remains unsafe unless the caller reliably provides these flags.

Static prompt paragraphs and example inputs are adapted from [the pinned public prompt contract](https://github.com/ticoteam/tico/tree/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src) under Apache-2.0. The source comments identify the changes. The snapshots stay in the separate checkout. Separating immutable wire strings from the renderer made it possible to test byte-for-byte output without translating the reference implementation.

Remaining gaps include full prefix digest comparison and recovery after compaction, a durable history cursor, live profile and subscription readiness, reply link scrubbing, interrupted-session repair and automatic retry, checkout-specific and cloud-machine instructions, old persistence formats, and all cross-process races beyond the store's file lock. The public runner never contacts a real provider.

## Input delivery

At 11:46 UTC on 2026-12-28 I traced the pinned `execute/stream.rs`, `drive.rs` and `hosts/codex.rs` callers. They distinguish an accepted steer from an input recorded as read. The new `engine/inputs.rt` stores IDs and phase changes in an owner-only append journal. The hub retains message bodies. Dispatch is recorded and synced before writing child stdin. A repeated message ID cannot issue another steer. After an uncertain write the worker stops. A successful write to a provider without read receipts allows acknowledgement. For Codex the root thread's matching `userMessage.clientId` must appear first. Subagent receipts do not count.

Unrecorded or refused steers and subsequent inputs wait in order. On a successful active turn they become a single continuation on the same child. On interruption, lease loss or an unconfirmed continuation they remain listed in `undelivered`. The marker `input-ack:{aid}:{mid}` stays stable over two bounded acknowledgement retries. A 404 settles the entry. A stopped, draining or lease-lost worker sends no new acknowledgement. Acknowledgements run concurrently with event uploads. Test these paths in the supervised provider scenarios documented in [providers.md](providers.md).

The synthetic host accepts runtime capability switches. Set `steer` or Claude's `echo` false to disable polling. The Antigravity handshake must name version 1.5.0 or newer. Its last requested prompt decides the result and all prompt replies contribute usage. Pi requires the matching RPC's success to acknowledge a steer. It clears queued messages before abort, waits up to two seconds for the reply and records returned texts as a scrubbed diagnostic. Recovery preserves ID and phase evidence only. The runner cannot reconstruct an ambiguous write from a previous child or recover message bodies without hub redelivery. Remaining gaps include per-request usage merging across continuation turns, arbitrary ordering across an in-flight input poll and terminal output, and installed CLI feature discovery.

## Goals and active session metadata

From 11:53 through 11:57 UTC I traced the pinned `execute.rs`, `drive.rs`, `goals.rs` and `continuity.rs` contracts. A successful session's fenced row can record a goal revision. A subsequent turn on the same task omits redundant setup for that revision. Interrupted turns mark their row so a resumed prompt asks the agent to check work before repeating it. A failed resumed turn that reports a missing session or refused transcript causes the next lookup to avoid reuse. Only reason codes, identifiers and revision stamps are stored. The completion's `session` field requires `run_session` on the attempt or in advertised features.

The worker rechecks a goal control's revision using the loopback hub before starting a child. A superseded control completes locally. Codex can set, pause, clear and continue a goal across native turns. Claude receives its task prompt directly behind its goal command. The worker attaches the goal ID and revision to lifecycle rows. It handles selected blocked, stopped and waiting statuses. The claim tests use `--turn` operations `goal`, `session_status` and `session_finish`. Supervised and protocol tests are in [providers.md](providers.md).

Limitations include cross-attempt continuation counts, transcript polling for missed Claude records, waiting markers embedded in quoted prose, inline retry of a failed resume, native goal replacement during fallback, delayed clearing after a pause, goal retries after lease loss and recovery of an interrupted turn with no terminal event. The local retry counts have per-attempt caps. Native and replayed provider results alone cannot prove behavior on a live deployment.
