# Heartbeat offers and behavior

The [pinned list](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/lanes.rs#L37-L82) has 35 base entries including the Linux jobs offer. The pin adds screen, browser, plan usage, computer logins and plain compute in that order when applicable. [Managed burst](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/runner.rs#L877-L880) appends one more. The table follows this order. Rows marked off remain implementation gaps. Every enabled service uses generated local inputs only.

D24 had nine defaults in reverse refusal order. A fixture list could add an offer without enabling its behavior. D25 removes that override, orders the nine according to the pin and enables four more defaults with supervised paths. The new defaults include harness allocation, capacity and source continuation, and voice calls. The isolated `private_lanes_v1` compatibility name is the pin's own exception. Its source comment says no local logic keys on it.

[The hosted test](../tests/capabilities.py) reads both pinned arrays and resolves their public constants. It checks their exact order against [negotiation.rt](../src/engine/negotiation.rt), then observes complete arrays on outgoing HTTP requests under default, attempted forced, and multi-service configurations. Indexed refusals remove all named entries against the original array. A bare list refusal removes burst first and then the first present entry in NEWEST_FIRST. That can remove a known burst suffix on a rolled-back hub. The pinned release list test in lanes.rs uses the ordinary capabilities without the extra burst suffix. The synthetic test includes it to expose that distinction.

## Observed arrays

[D25 managed HTTP diagnostics](https://github.com/ticoteam/runner-rattle/actions/runs/52316012305/job/161798345516) passed all seven traces. These observations use the diagnostic executable. The multi-service fixture excludes screen, which has its own two-stage test.

| Trace | Posts | Accepted | Effect |
|---|---:|---:|---|
| Default | 1 | 13 | Matches the ordered subset below |
| Force every offer plus an unknown name | 1 | 13 | No extra offers |
| Bare refusal of two leading rollback entries | 3 | 27 | Burst lease, then plain compute removed |
| Current, bare and indexed | 1 each | 29 | No refusal |
| 0.6.458, indexed | 2 | 25 | Both compute and both inbox values removed together |
| 0.6.458, bare | 6 | 24 | The same four plus the supported burst lease |

The [D28 admission job](https://github.com/ticoteam/runner-rattle/actions/runs/52318104752/job/161805542985) adds Make page to each array. It observed 14 defaults, 30 expanded offers and 29 when one candidate lacked the shared-login flag. A replaced candidate plus an archived row retained all 30. The floor accepted 26 with indexed errors and 25 with a bare refusal. Forcing arbitrary names still yielded only 14. The page test exercised two turns on a runner that sent the new offer.

## Development evidence by name

A path below identifies a test or implementation to inspect. Managed means a supervised runner talks to a synthetic hub. Replay means a narrower driver invoked the component. A wire observation alone establishes neither behavior nor a checked verdict. For outcomes see the [cohort log](development.md).

| Wire position and name | Offer gate | Evidence and remaining boundary |
|---|---|---|
| 1 task_lanes_v2 | Default | Managed busy lanes and legacy fallback in negotiation.py. Lane isolation in integration.py and worktrees/lanes.py. |
| 2 session_roots_v1 | Default | Managed child task shares the parent's checkout in worktrees/lanes.py. |
| 3 task_goals_v1 | Default | Provider and goal-log fixtures. Managed goal execution is partial. |
| 4 capacity_continue_v1 | Default | Managed busy provider retries and continuation in providers/capacity.py. |
| 5 source_continue_v1 | Default | Managed source replay and continuation in providers/source.py. |
| 6 model_sign_out_v1 | Synthetic accounts | Managed sign-out and restart in accounts/marks.py. |
| 7 model_remove_v1 | Synthetic accounts | [D27 managed](https://github.com/ticoteam/runner-rattle/actions/runs/52317437072/job/161803243727) accounts/offers.py checks confirmation, child invocation and profile removal. |
| 8 model_connect_v1 | Synthetic accounts | accounts/progress.py replays cancellation. Managed accounts/offers.py checks progress and verification without changing operator identity. |
| 9 claude_login_v1 | Synthetic accounts | Managed revision reporting in accounts/cases.py. No real credentials or native sign-in. |
| 10 turns_at_once_v1 | Default | Managed allocation and concurrent child barrier in integration.py and ci/overlap.py. |
| 11 private_lanes_v1 | Default | Compatibility marker in the pin. No distinct runner-side behavior. |
| 12 model_subscriptions_v1 | Synthetic accounts and plans from D37 | [Managed D34](https://github.com/ticoteam/runner-rattle/actions/runs/52321199522/job/161816117414) verified upfront label selection and rejected missing, stale and ambiguous candidates. |
| 13 inbox_rewrites_v1 | Synthetic inbox | [D48](https://github.com/ticoteam/runner-rattle/actions/runs/52329993715/job/161846303355) exercised a bounded synthetic Claude reply on the shared claim path. |
| 14 inbox_rewrites_v2 | Synthetic inbox | D48 also passed interactive Codex and ACP handshakes, approvals refused, and held or invalid replies in services/inbox.py. The job failed in an unrelated diagnostic fixture. |
| 15 attempt_credentials_v1 | Synthetic accounts, plans and attempt plans together from D52 | [D49](https://github.com/ticoteam/runner-rattle/actions/runs/52330442318/job/161847841861) checked payer and shell markers, missing labels, identity isolation and fallback suppression. D52 tests the offer on managed requests and its selective rollback. No real credential delivery. |
| 16 model_subscription_activation_v1 | Synthetic accounts and plans from D37 | [Managed D34](https://github.com/ticoteam/runner-rattle/actions/runs/52321199522/job/161816117414) exercised a deferred switch from Codex to Claude and refused unconfirmed activation. Synthetic metadata only. |
| 17 browser_exit_v1 | Off | Synthetic page commands do not implement an exit. |
| 18 threads_v1 | Default | Managed provider continuity in providers/threads.py and state/run.py. |
| 19 harness_allocation_v1 | Default | Managed started body differs for prepared and unallocated processes in wire.py. |
| 20 make_page | Default from D28 | [Managed D27](https://github.com/ticoteam/runner-rattle/actions/runs/52317437072/job/161803243264) checked two independent sessions, origin marker, isolated workspace variables, private checkout preservation and discarded reports after success and failure. Explicit publication by an external CLI remains untested. |
| 21 fork_session_v1 | Default | Managed fork claim in providers/threads.py. |
| 22 fresh_session_v1 | Default | Managed fresh claim and session restoration in providers/threads.py. |
| 23 plan_switch_resume_v1 | Synthetic accounts and plans from D40 | [D39 switches](https://github.com/ticoteam/runner-rattle/actions/runs/52324345887/job/161826835613) verified independent Codex receipts and cross-plan Claude and Antigravity continuation across process restarts. D40 and D41 later failed the separate automatic activation witness. |
| 24 voice_sessions_v1 | Default | Managed question and interruption sequences in voice/check.py. |
| 25 push_hints_v1 | Event stream and sync_bots | Event scheduling and local fetch fixtures. Managed end-to-end stale-push race remains open. |
| 26 voice_session_resume_v1 | Default from D38 | [Managed D36](https://github.com/ticoteam/runner-rattle/actions/runs/52322210650/job/161819567834) checks controller restart, idle exit, missing rollout, fresh primer and job isolation in voice/check.py. Abrupt controller death remains separate. |
| 27 voice_inputs_v1 | Event stream | Targeted call hints in events.rt, managed polling in voice/check.py. Joint wakeup needs evidence. |
| 28 relay_hints_v1 | Event stream | Event-driven polling in services/harness.py and relay timing fixtures. |
| 29 model_exit_v1 | Off | No general exit forwarding. |
| 30 antigravity_plan_v1 | Synthetic accounts, plans and ACP plans from D42 | [D39](https://github.com/ticoteam/runner-rattle/actions/runs/52324345887/job/161826835613) verified two format labels, setup refusal and private marker cleanup. No live auth state is moved. |
| 31 model_exit_claude_v1 | Off | No Claude exit forwarding. |
| 32 model_exit_codex_v1 | Off | No Codex exit forwarding. |
| 33 burst_preparation_v1 | Configured synthetic checkout pair | Managed repositories/burst.py requires local checkout verification to emit a preparation ticket. |
| 34 antigravity_acp_v1 | Default | Supervised ACP receipts in providers/acp.py and provider replays. Synthetic Connect remains partial. |
| 35 compute_jobs_v1 | Fake Docker and eligible probe if present | Simulated Docker lifecycle in services/cases.py. No Docker daemon. |
| 36 screen_v1 | Available synthetic display | Managed commands in services/optional.py, only after screen feature discovery. |
| 37 browser_v1 | Synthetic page list | Managed page commands in services/optional.py. No live browser. |
| 38 plan_usage_v1 | Synthetic accounts | Replay of plan-week reporting and managed usage reads in accounts/cases.py. The pin offers this unconditionally. |
| 39 computer_logins_v1 | Synthetic accounts, server feature and all current candidates opted in | D26 adds mixed and replaced assignments with archived rows in capabilities.py. The fixture feature flag supplies the initial config until a server config response arrives. |
| 40 compute_jobs_v2 | Successful synthetic plain probe and readiness_compute_jobs grant | Probe and job lifecycle in services/cases.py. Company config takes precedence over fixture features. The grant also gates compute readiness and the running list. |
| 41 burst_lease_v1 | burst_managed | Managed handback and refusal in handback.py, drain transitions in lifecycle/cases.py. |

No other name is eligible. Conditions are development gates and may be stricter than the reference. The omissions above remain in scope. No live infrastructure is required to test the public contracts.

The additional lane matrix uses the same generated registration across
successive refusals, including the screen offer. It compares the supported
set with the current and retained public request contracts, then drives
five simultaneous fake Pi tasks into the legacy claim fallback. Hold
expiration at ten minutes uses a unit clock. Independent provider and
service tests remain necessary to substantiate each advertised behavior.
