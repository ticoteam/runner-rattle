# Development log

All times UTC on 2026-12-28. The target is a full development runner. Results stay provisional until checked on the pinned Rattle compiler. Gaps stay open until a corresponding test passes.

| UTC | Observation and decision | Evidence or remaining work |
| --- | --- | --- |
| 11:13:52 | Started the unbudgeted goal and usage clock. The lead owns integration, CLI, execution, hub and measurement. Three GPT-6.3 Astra High workers took protocol hosts, delivery, and lifecycle models. | Goal counter at 11:18:56 reported 306,623 tokens and 303 elapsed seconds. Its per-agent and cache breakdown and cost are unknown. This is a snapshot, not an additive sample. |
| 11:14–11:17 | The first [capacity job](https://github.com/ticoteam/runner-rattle/actions/runs/52283050561) queued for 3m19s without a worker and was cancelled on a user policy change. Inspection and design continued throughout. | The [replacement](https://github.com/ticoteam/runner-rattle/actions/runs/52283690040) took 15 s on public ubuntu-24.04. It reported Linux x86-64, AVX2, four cores, 16,078,388 KiB RAM and 89G free. All new work uses standard hosted workers. |
| 11:18:58 | Started [bootstrap](https://github.com/ticoteam/runner-rattle/actions/runs/52283973220) at 2a9ab58. No release binary was available. The [documented bootstrap](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md) needs 32 GiB and four to six hours on 12 cores. | Split the upstream functions at compiler boundaries, use three parallel AnTT jobs, reserve swap on the ephemeral VM, and checkpoint reference evaluation before job expiry. Only the final stage compares both optimized trees. The compiler itself is outside the application proof. |
| 11:20 | The shared JSON codec retains original number spellings and validates surrogate pairs. The provider agent identified that module lookup documents name.rt and name/mod.rs. All three workers now use name.rt. | The Rattle Rust dialect supplies checked indexing and overflow behavior. Plain Rattle modules state additional postconditions for timing and lifecycle decisions. No proof verdict yet. |
| 11:21 | The library has TCP but cannot start a process. Keep the hub client, scheduling and host decisions in Rattle. Use a separate local process supervisor for synthetic children only. | Measure supervisor resources separately. A temporary Rust dialect diagnostic run can expose ordinary mistakes during compiler bootstrap. It provides no Rattle proof or performance result. |

## Accounting

Use the thread goal counter as an inclusive observation with unknown breakdown until independently reconciled. No raw sessions, accounts or usage logs belong here. First checked compile, first working turn, complete parity, final elapsed time, cumulative agent hours, wait totals, cold and warm samples, billed time, and change-study costs remain unmeasured. Track original Rust results separately through the comparison coordinator. The retry change stays deferred until the baseline is frozen.

## Diagnostic milestones on December 28

These times are from the hosted logs in UTC. The temporary compiler was rustc 1.100.1. The checks exercise the shared syntax subset. All corresponding Rattle verdicts are pending.

| Time | Revision and evidence | What changed |
| --- | --- | --- |
| 11:23:28 | [a93548c](https://github.com/ticoteam/runner-rattle/actions/runs/52284665324) | First supplemental compile and run. Delivery self-test and SIGKILL replay passed. EveryState matched all seven host and three drain schedules. Six isolated broken invariants returned 12 and the bad race trace returned 20. The isolated NeverParkWhileTurnStillRunning invariant still holds in the upstream broken model. |
| 11:26 | [b5cd53e](https://github.com/ticoteam/runner-rattle/actions/runs/52285139962) | Four provider reuse checks, ten normalized full replays and fourteen legacy event snapshots passed. The hosts select operations in Rattle. The Python replay driver supplies frames and compares them without displaying payloads. |
| 11:32 | [c104083](https://github.com/ticoteam/runner-rattle/actions/runs/52286064506) | Bazel resolved dependencies in a separate external module. The workflow showed green despite missing the compiler. The following change renamed the workflow and added a prominent graph-only summary. |
| 11:34:08 | [0c1a79e](https://github.com/ticoteam/runner-rattle/actions/runs/52286288644) | First working diagnostic turns. Three fake Pi processes covered concurrent claims, exclusivity, a lost claim response, failed uploads, an interruption and shutdown. The four public prompt snapshots, Git task setup and personal room checks passed. |
| 11:35–11:36 | [3c44e2c](https://github.com/ticoteam/runner-rattle/actions/runs/52286609970) | Twelve unit cases plus synthetic job recovery, side-job restart, rollback of watcher files after a failed report, and flight checks passed. The [initial inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52286610040) counted 1,561 test attributes with 508 unmapped, 1,050 tentative mappings and three permitted skips. |
| 11:36 | [Draft review](https://github.com/ticoteam/runner-rattle/pull/1) | The GitHub app returned 403 for draft creation. The authenticated GitHub CLI opened the same draft on the assigned branch. This cost less than one minute, estimated. |
| 11:40 | [d102ae2 inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52287284215) | The second mapping assigned candidate areas to another 26 tests. These remain pending individual verification. No reference test was promoted to a pass by this change. |

At 11:33 the aggregate goal counter showed 836,752 tokens and 1,172 elapsed seconds. The counter is cumulative. The three workers continued on subsequent assignments. Provider work expanded into prompts and optional integrations, lifecycle work into manifests and job handling, and delivery work into worktrees, disk cleanup and source inventory. Coordinator guidance replaced the original worker selection, clarified shared benchmark parameters, and reserved the separate Rust baseline for centralized measurement. No human intervention count is inferred from automated messages.

## Recovery and host integration

| UTC | Engineering record |
| --- | --- |
| 11:43–11:45 | [4f0ba74](https://github.com/ticoteam/runner-rattle/actions/runs/52287855678) passed eight cold child turns, the simulated pacing equality check and migrated disk cases in the supplemental suite. The interim goal counter at 11:45:33 showed 1,302,146 tokens and 1,900 elapsed seconds. |
| 11:46 | The delivery review found a retry identity defect. New rows could widen a previously sent request after a lost response. Saving the selected sequence range and negotiated compatibility mode before sending adds a journal sync. We will measure that cost in wall mode. Recovery tests now withhold the event reply until later output and a completion are durable, then withhold the completion reply across a second crash. |
| 11:46–11:48 | [4f85cee](https://github.com/ticoteam/runner-rattle/actions/runs/52288307781) passed simulated updater holds, launcher deferrals and four Codex retry cases. The [source scan](https://github.com/ticoteam/runner-rattle/actions/runs/52288307885) reported zero spelling warnings in 57 modules. Its checked job was skipped. The compiler is still in the reference stage. |
| 11:48 | The provider review found that a successful Codex RPC only accepts a steering request. The host also needs a matching parent user message before acknowledging the input to the hub. The input journal separates dispatch, application and acknowledgement. The lifecycle review distinguished ongoing inbox rewrite work from the obsolete fresh-install mail migration. |

| UTC | Hosted results and follow-up |
| --- | --- |
| 11:49 | [db5793e](https://github.com/ticoteam/runner-rattle/actions/runs/52288687248) passed two supervised SIGKILL recoveries with one provider launch, identical keys and bytes after each restart and ordered delivery of late events. |
| 11:50 | [99e6234](https://github.com/ticoteam/runner-rattle/actions/runs/52288797335) passed all 15 supervised provider jobs with repeated inputs, unavailable acknowledgements, unread messages and carried followups. [584fd9f](https://github.com/ticoteam/runner-rattle/actions/runs/52288957561) passed serial synthetic inbox rewrites and staged repository setup. |
| 11:51 | [5599960](https://github.com/ticoteam/runner-rattle/actions/runs/52289102607) passed release, version and source fingerprint checks and Git-backed cleanup on private synthetic clones. The development fingerprint follows the pinned framing and truncated SHA-256 scheme with the Rattle sources, build files and local supervisor. |
| 11:53 | The active release updater reads SQLite attempts during execution. A read-only import would leave this reader blind to new work. This is a parity gap until the original read is exercised over claim, running, completion, stop, lease loss and restart. The SQLite adapter will need separate accounting. |
| 11:54 | [e9376f1](https://github.com/ticoteam/runner-rattle/actions/runs/52289296358) **failed** after the provider and job checks passed. A fake child exited between enumeration and inspection in the restart fixture. The harness now tolerates a vanished entry, still requires exactly one matching executable and retains the pidfd identity check. Cleanup releases a withheld reply before waiting for shutdown. The second timeout obscured the first error for ten seconds. |
