# Synthetic background work

The target is [afterwatch.rs](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/afterwatch.rs). The implementation in [afterwatch.rt](../src/afterwatch.rt) is disabled by default. It uses the same [Linux helper](processes.md) as the explicit reaper. Only fixture processes under a disposable supervisor participate.

Set `synthetic_afterwatch` in the synthetic runner config. The fake Claude provider emits a `fixture_background_kept` frame containing task identifiers, pids and display descriptions. The runner saves a scrubbed record to `background.json` before sending KEEP to the current child handle. It closes the turn while the helper retains its adopted descendants. A reminder names active tasks in future prompts for the same bot and session. A live deadline, one hour by default, can be shortened with `synthetic_watch_limit_ms`. At expiry the runner asks the same child handle to terminate the remaining workload. Stored pids are lookup keys for a signed exit status. No signal target comes from a journal entry.

After helper exit, the runner posts one logical background-done notification per attempt. It retries transient errors after ten seconds by default. The tests use a shorter interval via `synthetic_watch_retry_ms`. Within a process the serialized payload and idempotency key remain fixed across retries. Each output tail is redacted against `synthetic_watch_grants` and trimmed to at most 2,000 characters. On restart, a turn marked as having held sensitive values receives a generic withheld message instead of output. An old record with no sensitivity field also loses its description. The persisted input contains no raw command or custom output path. A restart after ambiguous delivery may rebuild a withheld payload with the same idempotency key. Hub handling of that conflict remains unverified.

The parked fake Pi process can emit `fixture_late_reply` with text and asked questions. Values are scrubbed before transmission. Late replies use a separate idempotency key with up to six tries and have no restart journal. The fixture does not connect to real Antigravity, observe a wake callback or authorize user commands.

## Evidence and remaining gaps

The [loopback fixtures](../tests/afterwatch/run.py) cover two synthetic descendants with independent sessions, timeout termination, live redaction, legacy records, restored sensitive records, a parked reply and interruption by SIGKILL. The hub fails the first notification and compares both request bodies and keys. On runner death the supervisor terminates its own remaining children, so recovery exercises status and notification replay only. There is no reattachment to a process after a supervisor restart. Exact subtask attribution, notification history retention, real helper paths, unsupported platforms and concurrent writers remain gaps. Process control, HTTP, redaction, timing and file persistence need behavioral evidence beyond any scalar proof.

The work began around 12:30 UTC on 2026-12-28. The first design reused a single child handle per attempt because the synthetic helper owns the entire subtree. This also avoids trusting an old pid after restart. The SIGKILL scenario was added around 12:41 UTC. No additional agents or local execution were used.

[Diagnostic 52296820869](https://github.com/ticoteam/runner-rattle/actions/runs/52296820869) passed the initial watcher cases. [Diagnostic 52297611277](https://github.com/ticoteam/runner-rattle/actions/runs/52297611277) also passed the watcher crash scenario. An unrelated updater-reader assertion failed during that diagnostic. These results concern only the syntax-subset diagnostic.

## Selective managed handoff

D106 addresses a handoff that previously stopped sweeping every adopted
child. The runner sends a list of up to 32 distinct task PIDs over a private
one-shot pipe to that attempt's helper. These numbers can exempt a waitable
child from cleanup. They cannot select a signal target. The helper enumerates
only its own children and forgets an exemption on reap. A later stop cancels
the exemptions. The separate standalone reaper fixture keeps its historical
whole-family mode. Neither the pipe nor the C helper is covered by Rattle proofs.

A cleanup receipt precedes completion on handoff, with a two-second bound.
It counts SIGKILL exits after leader exit and uses only coarse program classes.
This cannot attribute an independent simultaneous kill, distinguish a mixed
set precisely or certify which task created a given process. The afterwatch
fixture uses generated PIDs, a synthetic Claude answer, recorded shell exits,
a double fork, session separation and a bystander outside the owned tree.
The cutoff without a PID receipt differs from pausing discovery itself.
The [D106 diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52359268863/job/161946703330)
passed the managed cases and reaper checks on Linux. Checked results for this
change are pending.
