# Account and sign-in fixtures

This service runs only with `synthetic_accounts` enabled. The line driver accepts one JSON object on `--accounts` with `config` and `events`. It never starts children or connects to any service. The integrated engine uses the same scheduler with a disposable working directory, the loopback hub and a fake `login.py` child. The tests use reserved email domains, invented plan names and numeric revisions. No provider login, real token, authentication file or external endpoint participates.

## Inputs and outputs

* `config.runtimes` supplies per-runtime rows and optional named `profiles`. A synthetic Codex status can contain `account.type`, `email` and `planType`. A synthetic Claude status can contain `loggedIn`, `authMethod`, `email`, `orgName` and `subscriptionType`. The account projection selects valid fields and excludes long unbroken identifiers, token-like strings and addresses outside reserved example domains.
* `config.fixture_epoch_s` supplies a Unix timestamp for the synthetic clock. `at_ms` advances elapsed time. `weekly` selects a unique seven-day Codex window. Ambiguous or absent windows report unavailable. Invalid usage percentages and reset times report failed. A valid five-hour window can accompany it.
* `tick` asks for logins, subscription refreshes and provider usage. A shared inbox poll can return both inbox and account work. `answer`, `in`, `exit`, `shutdown` and `hint` advance the scheduler. Every accepted work request and verified child response carries a true `synthetic` flag. An account change requires both a successful exit and a `verified` result. Switch and remove also require the server to accept the finishing state. A later sign-out invalidates a pending result. A transient refusal schedules the report again.
* `start` takes a fixture attempt ID and `synthetic_subscription` with an opaque plan ID, runtime, kind, revision and true synthetic marker. `rotate` advances the revision for every holder. `end` releases a holder, optionally retaining a parked login for 120 seconds. The control flow models plan binding and reference lifetimes. It never delivers a credential to a process. `reject`, `replace` and `forget` exercise rejection expiry and stale result handling.
* The supervised CLI's opt-in `profile login` checks an isolated fake profile through the child. Only the sanitized result reaches stdout. The runtime overlay and profile heartbeat summaries are in memory.

## Evidence and gaps

Run `bash tests/accounts/run.sh BINARY` in the trusted hosted workflow. The reference files below are relative to the pinned runner source. The [first account diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52292944085) passed the initial shared-syntax cases under rustc. The later supervised subscription handoff and rejection cases await verification. Checked compilation, proof and checked execution remain pending.

| Reference | Synthetic case in tests/accounts/cases.py | Remaining boundary |
| --- | --- | --- |
| accounts.rs, profiles.rs | `identity` projects Claude and Codex metadata. `exercise` observes profile status in an actual loopback heartbeat. | No native account reader, installed CLI or OS-level profile isolation. |
| login.rs, login_tests.rs | `session` covers switch confirmation, cancellation, refusal, report retry and exit without verification. `exercise` invokes the fake CLI and loopback relay. | No browser or device flow, interactive code handling, account import, home replacement, PTY or real logout. |
| signin.rs | `plans` forgets a login before a pending reply returns. `refusals` checks profile and bot scope, grant revision, five minute expiry and source precedence using boolean availability flags. | Login rejection has a simulated clock. Real key files, headless login and operator key refresh are absent. |
| model_subscriptions.rs | `plans` covers binding, two live holders, forwarded revisions, stale updates, release and idle expiration. `exercise` runs a fake Claude turn, observes a label under revision 3, advances it to revision 4 and checks removal after release. | No credential delivery, cache rewrite, external fallback selection, OS home lifecycle or provider-side refresh. |
| claude_login.rs, subscription_refresh.rs | `identity` checks valid, ambiguous and invalid windows. `session` checks timeout. `exercise` checks usage and refresh uploads through a fake child and a loopback server. | Both fake providers emit the same usage fixture format. No account quota discovery, actual usage service, activation or renewal occurs. Pending reports are retained only in memory. |

The account worker began around 12:08 UTC on 2026-12-28 after the service and event work. The same subagent handled both. Per-agent token and cost breakdowns are unavailable.
