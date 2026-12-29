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

Remaining gaps include full prefix digest comparison and recovery after compaction, cursor recovery after unconfirmed turns, live profile and subscription readiness, automatic repair and retry of interrupted sessions, automated remote synchronization notices, old persistence formats and cross-process races beyond the store's file lock. The public runner never contacts a real provider.

## Input delivery

At 11:46 UTC on 2026-12-28 I traced the pinned `execute/stream.rs`, `drive.rs` and `hosts/codex.rs` callers. They distinguish an accepted steer from an input recorded as read. The new `engine/inputs.rt` stores IDs and phase changes in an owner-only append journal. The hub retains message bodies. Dispatch is recorded and synced before writing child stdin. A repeated message ID cannot issue another steer. After an uncertain write the worker stops. A successful write to a provider without read receipts allows acknowledgement. For Codex the root thread's matching `userMessage.clientId` must appear first. Subagent receipts do not count.

Unrecorded or refused steers and subsequent inputs wait in order. On a successful active turn they become a single continuation on the same child. On interruption, lease loss or an unconfirmed continuation they remain listed in `undelivered`. The marker `input-ack:{aid}:{mid}` stays stable over two bounded acknowledgement retries. A 404 settles the entry. A stopped, draining or lease-lost worker sends no new acknowledgement. Acknowledgements run concurrently with event uploads. Test these paths in the supervised provider scenarios documented in [providers.md](providers.md).

The synthetic host accepts runtime capability switches. Set `steer` or Claude's `echo` false to disable polling. The Antigravity handshake must name version 1.5.0 or newer. Its last requested prompt decides the result and all prompt replies contribute usage. Pi requires the matching RPC's success to acknowledge a steer. It clears queued messages before abort, waits up to two seconds for the reply and records returned texts as a scrubbed diagnostic. Recovery preserves ID and phase evidence only. The runner cannot reconstruct an ambiguous write from a previous child or recover message bodies without hub redelivery. Remaining gaps include per-request usage merging across continuation turns, arbitrary ordering across an in-flight input poll and terminal output, and installed CLI feature discovery.

## Goals and active session metadata

From 11:53 through 11:57 UTC I traced the pinned `execute.rs`, `drive.rs`, `goals.rs` and `continuity.rs` contracts. A successful session's fenced row can record a goal revision. A subsequent turn on the same task omits redundant setup for that revision. Interrupted turns mark their row so a resumed prompt asks the agent to check work before repeating it. A failed resumed turn that reports a missing session or refused transcript causes the next lookup to avoid reuse. Only reason codes, identifiers and revision stamps are stored. The completion's `session` field requires `run_session` on the attempt or in advertised features.

The worker rechecks a goal control's revision using the loopback hub before starting a child. A superseded control completes locally. Codex can set, pause, clear and continue a goal across native turns. Claude receives its task prompt directly behind its goal command. The worker attaches the goal ID and revision to lifecycle rows. It handles selected blocked, stopped and waiting statuses. The claim tests use `--turn` operations `goal`, `session_status` and `session_finish`. Supervised and protocol tests are in [providers.md](providers.md).

Limitations include cross-attempt continuation counts, native goal replacement during fallback, delayed clearing after a pause, goal retries after lease loss and recovery of an interrupted turn with no terminal event. Claude transcript polling is limited to opt-in synthetic logs. The local retry counts have per-attempt caps. Native and replayed provider results alone cannot prove behavior on a live deployment.

At 13:32 UTC I added quoted and escaped waiting markers and the older goal suffix to the renderer. The `waiting_lines` test covers the reported reason and objective length. A declined task goal can still run as an ordinary prompt. It leaves the revision unsaved, so a subsequent task turn can set the native goal again. See `tests/providers/threads.py`.

[Diagnostic run 52290006207](https://github.com/ticoteam/runner-rattle/actions/runs/52290006207) passed the first goal controls, supervised goal continuation and revision gate, turn checks and provider replay on the shared Rust syntax subset.

## SQLite session and input mirror

At 12:00 UTC the provider worker added `src/state/continuity.rt` with the delivery worker's bound statement names. The supervisor exposes statements on the synthetic registration database only. Input phases are appended and synced to a per-attempt journal before mirroring them to `inputs`. A journal entry takes precedence over the SQLite copy. A database-only entry with uncertain delivery is treated as dispatching and blocks new delivery.

For a reusable thread, the worker restores a SQLite session only if no matching local row exists and both the conversation's clear epoch and the computer fence match. A malformed local ledger prevents import. Sensitive profile, personal and model-specific scopes have a separate composite conversation key. The saved thread, interruption or refusal marker, goal revision and cursor import in one local append. The SQLite mirror updates `sessions`, `session_epochs`, `session_repo_rules` and `session_cursors` together. A mirror write failure stops the operation. Runtime decisions remain in Rattle. The bridge executes parameterized statements.

The supervised child tests seed an isolated legacy-shaped row and a moved session, exercise a resumed turn after interruption, repeat a goal revision and write a cursor. They inspect the resulting phase, fence, revision, thread and cursor records. No installed database or production service is queried. Pending work includes compaction and pruning of these local journals, complete handling of renamed legacy scopes, atomicity across both stores, migration of side sessions and recovery of in-flight controls after a crash.

[Diagnostic run 52290924795](https://github.com/ticoteam/runner-rattle/actions/runs/52290924795) passed the SQLite session and input checks. [Run 52291543735](https://github.com/ticoteam/runner-rattle/actions/runs/52291543735) repeated them alongside the voice scenarios. The expanded supervised script exercises 22 jobs. Additional readiness and company skill checks are described in [material.md](material.md).

## Prompt receipts

At 12:35 UTC I added `turn/cache.rt` and `tests/providers/prompts.py`. A Claude or Pi job can reuse unchanged standing sections, task details, pipeline and stage notes, or repository guidance on its saved thread. Only fingerprints and a numeric context estimate are saved to the receipt. The worker clears the previous context estimate before delivery and writes a fresh one after successful completion. A full prompt is required after interruption, compaction, a side session, unknown usage or an estimate of at least 60 percent of the configured window. A missing synthetic `fixture_guidance` revision prevents abbreviation of standing instructions. The runner never reads real guidance files for this decision.

If `run_notes` is enabled, the completion reports each note list as given, held or retracted. A Claude compaction boundary during a running turn restores the omitted text through a follow-up. Repeated boundaries get the same restoration. A Pi compaction invalidates the receipt. The next turn then receives the complete text. These are development approximations. The context estimate uses the last observed token counter, the synthetic guidance identity replaces filesystem hashing, and Pi restoration during a turn remains open.

Codex 0.171 and later receive selected fixed instructions via `additionalContext`. The task, finance data, message, and run header stay in the editable prompt. Missing and older version strings keep all instructions inline. The supervised tests check the representation received by the child. `tests/turn/check.py` also checks the headroom boundary, page references, bounded meeting and page lists, task checkpoints and dynamic prompt sections.

## Task fallback sessions

An explicitly requested profile restricts fallback to providers with profile support. An inferred default profile permits a Pi handoff. `tests/turn/check.py` exercises both routes. The same test covers `scrub_reply` on a final reply with a Unicode label, a bare local URL and an ordinary web link. The replacement text retains the pinned wording about the runner's Mac even on Linux.

At 12:50 UTC I added `tests/providers/side.py` and extended the existing task-model session key to named provider fallback on a task. A fallback can resume its own model's thread. A second model receives a separate key, while a subsequent primary turn gets the original thread and a note about work done elsewhere. The checkpoint is repeated on resumed fallback turns. Matching notes may be withheld. The synthetic `config.compact_first` claim compacts the primary first and creates a fresh fallback thread if the primary still reaches its limit. Ordinary chat fallback remains disposable. The supervised case uses nine jobs and examines the local journal, SQLite rows and loopback completions. Remaining gaps include source continuation adoption, old model subscription binding names, and transactionality across the fallback and primary side markers.

At 15:56 UTC I added five pairs of synthetic Claude fallback claims. They cover a lost side session, an epoch change, an explicit profile change, a chat and a reusable task. A missing session keeps the fresh fallback reason when Claude restarts, and its prompt carries the checkpoint again. Structured messages identify the selected model and whether the primary was unavailable or had reached its usage limit. Model and harness labels are bounded. Raw prompt fixtures keep their existing text. The test changes the requested profile directly and does not modify a login.

At 16:02 UTC I added a single replacement notice for missing, rejected, interrupted and unsuccessfully compacted sessions. It names the task checkpoint when present. A stateless bot receives task-chat guidance and no instruction to consult memory. Three supervised claims cover a first stateless task turn, a missing transcript and another resume of that task. A regular Claude fixture checks that an ordinary session can also consult memory. The unit tests bound normalized runner labels by Unicode character count and distinguish a missing thread from a transient fault.

D80 connects prompt context to a generated linked Git checkout and a protected cloud fixture marker. Incoming claims cannot supply the machine, checkout or synchronization result. A marker and local systemd setting control the two machine notices. The managed session uses its local branch and explicitly describes the absence of a remote. It offers note commits only under the local note policy. The direct renderer exercises remote wording and a sync error. Shared branch guidance is still the pinned general text. Managed remote synchronization is open. On resume, identity remains visible, checkpoint text stays outside the task fingerprint and changes to the four task clock fields alone do not resend the task.

### Goal explanations and Claude command discovery

The last assistant answer precedes the goal judge's explanation when a
waiting line pauses a goal. Clear requests skip that inference. The
comparison strips the same standing suffix from both objectives.

Claude readiness merges builtin commands, repository skills and commands,
then the most recently staged company skills. The combined menu is bounded
at 30 entries. Descriptions come from the first 8 KiB of regular files.
Linked files are skipped. This pass reads frontmatter again at readiness
time and has no hot cache. The generated fixture exercises discovery and
staging, without executing any of the menu entries.
