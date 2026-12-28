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
