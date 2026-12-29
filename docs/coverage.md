# Reference inventory and evidence rules

The target is [runner-rs at c4cf6bd113](https://github.com/ticoteam/tico/tree/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs). A trusted, GitHub-hosted ubuntu-24.04 workflow with that object in the reference checkout can run `python3 ci/inventory.py reference/runner-rs`. Publish the resulting `inventory/` directory with the run. The generator uses Git tree and blob reads against the pinned hash. It never imports reference code, launches a provider, reads a live configuration or emits source bodies, fixture contents, filesystem roots or logs.

## Reading the inventory

The [first hosted inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52286610040) found 225 tracked paths, 6,639 declarations, 286 manifest key paths, 176 platform predicates and 1,561 test attributes. It resolved all 1,561 source names, including 33 ignored tests. The first mapping had 1,050 area candidates, 508 unmatched tests and three explicit mail omissions. The largest unmatched source was disk_clean.rs with 59 declarations, followed by follow.rs with 27 and gateway_relay.rs with 22. Newer mappings include synthetic disk and gateway cases. They do not change the first run or establish any individual pass.

| Artifact | Evidence and limits |
| --- | --- |
| summary.json | Counts discovered on this run, ignored tests and unresolved attributes. An unknown pass count stays null. |
| files.jsonl | Every tracked path, including build metadata, harnesses, source, non-Rust assets and replay fixtures. Rust rows also carry test attribute and name counts. |
| tests.jsonl | Source location and function name for each recognized test attribute, including ignored and asynchronous tests. Use file plus line as the identity when names repeat. |
| features.jsonl | Declaration inventory for functions, modules, structs, enums, traits, types and constants. Function rows include a name-based call count and up to three possible call sites. Local methods with the same name can collide. Dynamic dispatch, callback registration and implicit calls can be missed. |
| cli.jsonl | Commands and subcommands from main.rs plus global flags and the gh entry point. Alias, option parsing, output and exit-code parity need separate behavioral tests. |
| manifests.jsonl | Key paths from Cargo and the four provider TOML manifests. Neither installed versions nor working provider behavior follow from these rows. |
| platforms.jsonl | Explicit platform and target predicates at their source locations. A guard can be negated or nested. Read the linked source for the complete expression. |
| omissions.jsonl | Fixed-policy references and mail startup call sites. The removal rationale is below. |
| extraction_gaps.jsonl | Test attributes without a recognized function and named macro templates requiring review. A zero count does not imply macro expansion or target-specific compilation was checked. |

The source scan masks comments, character literals and strings. It records source test names independently of enabled target, feature switches or ignored status. It cannot expand macros or prove equivalence to a compiler-generated test list. Compare the eventual native reference test list and retain generated tests as separate rows. Platform behavior can also be selected by runtime branches, environment variables, tools or dependencies.

**Candidate-only** means an area of this implementation and a possible test entry point exist. It does not mean this particular feature exists, runs, or passes. A candidate test may exercise only an adjacent function. **Unmapped** identifies a remaining gap. Both carry an unknown checked result. Keep diagnostic runs of the shared syntax subset separate from checked Rattle results. The generated inventory does not automatically promote any row based on a suite exit status.

Every test defaults to **individual-gap** when its module has a candidate or **unmapped-gap** when it does not. The test_gaps.jsonl ledger contains both groups. An area_test_hint points to an adjacent test file without asserting a scenario match. Only a line-indexed review can mark a row **partial-fixture** and assign a specific scenario. That review currently includes disk cleanup, SQLite, repository management, checkout groups, Git locks and repository safety. Classifying a pressure threshold or guard in a fixture cannot establish full parity for a test involving real Git history, process handles or mounts. The SQLite fixture simulates an intervening result during the initial assignment request. It does not model arbitrary writers competing with live turns.

## Feature map

| Public contract or service | Implementation and evidence to inspect | Open boundary |
| --- | --- | --- |
| CLI, config, enrollment, profiles, screen, flight | [CLI](../src/cli.rt), [entry point](../src/main.rt), [turn checks](../tests/turn/check.py) | Simulated development commands only. Real enrollment, subscriptions, screen provisioning and installation are out of scope. |
| Codex, Claude Code, Antigravity, Pi and normalized transcripts | [Providers](../src/providers.rt), [replay checks](../tests/providers/replay.py), [provider notes](providers.md) | Compare the event and frame sequences for each covered fixture. Live accounts and provider installations remain excluded. |
| Manifest, launch, prompt, sessions, jobs and helpers | [Manifest](../src/manifest.rt), [turn](../src/turn.rt), [service cases](../tests/services/cases.py) | Operator integrations and behavior outside the synthetic harness require individual evidence. |
| Claims, lease handling, hub requests, child control and concurrency | [Engine](../src/engine.rt), [hub](../src/hub.rt), [supervisor](../supervisor.py), [integration checks](../tests/integration.py) | Python process control is outside Rattle proofs. Include its cost for end-to-end measurements. |
| Child shutdown and status | [Process notes](processes.md), [fixture reaper](../tests/reap/run.py) | Linux subreaper for synthetic providers only. No unrestricted command launcher. |
| Background commands and late replies | [Watcher notes](afterwatch.md), [fixtures](../tests/afterwatch/run.py) | Real subprocess retention and status under a fake provider. Restarts retain metadata only. |
| Idle exit, turn users, workspace sharing and isolation | [Isolation notes](isolation.md), [fixtures](../tests/isolation/run.py) | Loopback idle timer and temporary file operations. Privileged runtime behavior and identities are modeled. |
| Flight diagnostics and redaction | [Flight](../src/flight.rt), [diagnostic checks](../tests/flight/check.py) | Use only synthetic grant labels and strings. Production telemetry is excluded. |
| Upload pressure, streamed delivery, restart and retained history | [Delivery notes](delivery.md), [checks](../tests/delivery/test.sh), [workload](../tests/delivery/run.sh) | File format, scheduling and synthetic hub differences are documented separately. |
| Active SQLite state and updater visibility | [State notes](state.md), [reader and restart tests](../tests/state/run.py) | Python SQLite bridge outside Rattle proof coverage. The host SQLite version can differ from the reference bundled version. |
| Worktrees, cleanup, rooms, task assignment and Git fixture | [Worktree notes](worktrees.md), [local Git test](../tests/worktrees/run.py) | Only synthetic local repositories. No remote publication, token exchange or operator secrets. |
| Local repository manager, mirrors, groups, Git gate and installation boundary | [Repository notes](repositories.md), [fixture checks](../tests/repositories/run.py) | Group and ownership changes are modeled. Git operations use generated local fixtures. |
| Disk pressure, aging and cache removal | [Disk notes](disk.md), [fixture checks](../tests/disk/run.py) | Disposable filesystem fixtures and supplied machine readings only. |
| Browser, screen, search, relay and MCP | [Integration notes](integrations.md), [fixture checks](../tests/integrations/check.py) | Real desktops, account access, live traffic and operator configuration are excluded. |
| Release and drain model schedules | [Lifecycle notes](lifecycle.md), [model checks](../tests/lifecycle/run.sh) | Preserve the seven release and three drain schedules, model verdicts and broken controls separately. |
| Other files and tests | Review each unassigned source location in the generated ledgers. | Every unverified row remains open. |

## Deliberate omissions and platforms

* The [reference pacer](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/upload_pace.rs) places FIXED behind its test gate. The [streamed workload](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/upload_pace/streamed.rs) uses it in the benchmark and comparisons. Production pacing in the experiment uses the adaptive policy. Only the benchmark harness offers fixed scheduling.
* [Startup](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/main.rs#L614) calls the one-time [retirement routine](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/mail_retire.rs). Its tests cover repeated retirement, protecting operator-selected files and unlinking symlinks safely. Fresh development stores never contain that retired copy. The rewrite omits this step and skips those tests. **Upgrade gap** — it would leave historical mail data and obsolete connector artifacts behind. Existing installations are unsupported.
* A declaration with zero lexical calls supplies no basis for removal. Any additional proposed removal needs evidence about callers and tests. No unmatched behavior is classified as obsolete by this inventory.
* Rattle targets x86-64 Linux. macOS, Windows and non-x86-64 systems remain unsupported here. No evidence establishes container user separation, platform-specific process controls, system package setup, production telemetry, certificate behavior or program updates outside simulated endpoints.

On 2026-12-28 at approximately 11:31 UTC, the delivery and worktree contributor began the inventory pass. The script was handed off around 11:34 UTC. Source locations replace copied test bodies to keep artifacts small and public. The scanner is descriptive. Test outcomes, compiler verdicts and timing evidence are tracked separately.

### Parked-child cases with multiple fixtures

Use one ledger row for each [pinned execution test](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/execute/tests.rs#L4801-L4861). The indexed scenario for lines 4801, 4837 and 4847 is in [park.py](../tests/providers/park.py). Additional evidence in [capacity.py](../tests/providers/capacity.py) covers idle death followed by cold session resume, a completed turn immediately followed by EOF and a selected child exiting during start acknowledgment, respectively. Never add those observations to the count a second time.

## D82 inventory checkpoint

[8304079](https://github.com/ticoteam/runner-rattle/actions/runs/52350682410) counted 1,561 reference tests. There are 1,296 partial fixture links, 256 individual gaps within mapped areas, six gaps without a module mapping and three fresh-install exclusions. No checked pass count is inferred. The six unmapped cases cover pending-bot credential migration, reference resolution, TLS fallback, a Docker cleanup path, a repeated-checkout benchmark and panic propagation. These remain open. The detailed per-test reasons, pinned links and candidate modules are in the reference-inventory artifact.

## Hosted execution records

The checked job now joins its pinned inventory with process exit records
from the same revision and run. See `fixture-evidence.jsonl` and
`fixture-summary.json` in the resources-checked artifact. Each reference
row retains its original scope and an independent result for each binary.
A passing fixture means every observed invocation of that script succeeded.
Several references can point to one invocation. Counts are reference rows,
not independently proven assertions. An imported module without a direct
invocation and a unit test inside the compiled crate have no direct
script record. A skipped stage supplies no successes.

Accounts, lifecycle and service scripts now record nested process costs
and keep running independent cases after an earlier failure. Their parent
measurements already include those children. Do not sum parent and child
rows. The job remains red after any failure.

## D102 inventory checkpoint

[2c879ae](https://github.com/ticoteam/runner-rattle/actions/runs/52357575223)
has 1,345 partial links, 207 individual gaps, the same six unmapped tests and
three fresh-install exclusions across 1,561 pinned tests. This is 49 new fixture
links since D82. No claim of test equivalence follows from the mapping. The
largest remaining sets are Git worktree behavior (42), gateway relay (14),
redaction (12), Codex (11), Claude (10), the CLI contract (10) and browser
exit (10). Run-specific execution belongs to the checked workflow artifacts.
D101 and later retain an early resource checkpoint for the checked binary
before the optimized build.

The [D123 inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52367796370) records 1,402 partial links, 150 individual gaps, six unmapped cases and three fresh-install exclusions across 1,561 tests. That adds 57 links since D102. The 33 upstream ignored cases are tagged separately. Extraction gaps were zero and the pass count remains unknown. The [D121 storage job](https://github.com/ticoteam/runner-rattle/actions/runs/52366829740/job/161972538828) passed the scratch cases including deleted-index and permission controls, but failed worktree maintenance.

## Candidate audit, 2026-12-28 UTC

The green [410aa47 workflow](https://github.com/ticoteam/runner-rattle/actions/runs/52365059311) recorded 1,071 reference rows linked to a successful fixture in each build mode, 316 without a separate invocation record, 171 gaps and three fresh-install omissions. No reference row is certified equivalent by these counts. The later [a6e2859 source inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52373875383) lists 1,408 partial fixtures, 144 individual gaps, six unmapped gaps and three omissions. Those counts describe mappings and cannot be combined with the older pass results.

The worktree suite now records entries and returns for nested exercises separately in `worktree-cases.jsonl`. Each record identifies the module, method, outcome and elapsed time within its enclosing process. The parent still fails if any case fails. Never add nested time or CPU consumption to the enclosing resource measurement. Missing calls stay unobserved.

| High-impact behavior | Evidence | Remaining gap |
|---|---|---|
| Streaming, retries, loss and restarts | [A1 runtime audit](performance.md), delivery journal tests, normalized host transcripts and managed provider cases | The direct HTTP workload bypasses the provider harness. The separate real-process overlap test covers concurrency but uses short outputs. The supervisor and SQLite bridge contribute measurable work. |
| Cleanup and keeper ownership | [Six-second wait and failed receipt](https://github.com/ticoteam/runner-rattle/actions/runs/52374844338/job/162000119570), [Codex revision and inode change](https://github.com/ticoteam/runner-rattle/actions/runs/52378545663/job/162012795553) | Simulated wait error after real exit. No provider login files. Personal checkouts still use separate processes. A missing exit receipt can delay turns sharing a checkout. |
| Git data preservation | [Interrupted creation](https://github.com/ticoteam/runner-rattle/actions/runs/52370572201/job/161985400896), [rejected history](https://github.com/ticoteam/runner-rattle/actions/runs/52373875142/job/161996807825), [edited fast-forward](https://github.com/ticoteam/runner-rattle/actions/runs/52376471318/job/162005672921) | Local peers and explicit fixture transfer. Divergent publication, merged notes and automatic migration of dirty work require further logic. |
| Space pressure | [Real removals beside drafts](https://github.com/ticoteam/runner-rattle/actions/runs/52377380391/job/162008780237) | Verified file lengths and actual removals. Free-space readings are synthetic. Parking and retained drafts recover no space. |
| Platform and external processes | GitHub-hosted Linux x86-64, generated provider children, loopback hub, process locks and helper exits | Native macOS, non-x86 platforms, system service enforcement, real browsers and operator account flows remain unsupported. Live external effects are outside this experiment. |
| Checked builds and models | Proof, debug, full application, unit and optimized phases have passed together on earlier revisions. Both functional modes include models and negative controls. | Recent diagnostic jobs do not replace checked builds. Repeat the complete native workflow on unchanged source and tests before selecting a comparison candidate. |

The [359be6f inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52379512850) extracted 1,561 reference tests without extraction gaps. It records 1,416 partial fixture links, 136 individual gaps, six unmapped gaps and three fresh-install exclusions. The 33 ignored reference tests are a separate attribute. The six unmapped tests cover credential migration, reference resolution, TLS trust-store fallback, Docker user cleanup, a shared checkout benchmark and worker panic propagation.

Both the [first run](https://github.com/ticoteam/runner-rattle/actions/runs/52379512857)
and [repeat](https://github.com/ticoteam/runner-rattle/actions/runs/52380158529)
passed at 359be6f. In each run, both checked and optimized fixture summaries
linked 1,206 reference rows to successful invocations. The other 210
partial links lack direct invocation records. The 142 gaps and three
exclusions remain separate. One passing fixture can be linked to several
reference rows. These are counts of evidence links, with equivalence unknown.

The [28ceb1f inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52387324121)
has 1,420 partial links, 132 individual gaps, six unmapped and three
exclusions. The [first complete native result](https://github.com/ticoteam/runner-rattle/actions/runs/52387324325/job/162043244797)
passed the proof, debug, checked suite, unit, optimized and optimized suite
phases. Each mode linked 1,210 reference tests to passing fixtures. The
remaining 210 partial links have no direct execution record.

The [additional native run at e733fb8](https://github.com/ticoteam/runner-rattle/actions/runs/52389704934/job/162051259189)
produced the same application fingerprint, `a9d4b85e197c50db`.
The [revision difference](https://github.com/ticoteam/runner-rattle/compare/28ceb1f...e733fb8)
covers measurement tooling and workflows. Application, proof and test
inputs and the native check commands were unchanged. Comparing the two
artifacts as multisets gives identical results for all 313 phase names,
build modes and exits, 1,561 fixture rows and 72 worktree case records
after excluding run identity and timing. Each suite reproduced both
EveryState base checks, ten schedules and the same negative controls.
Six isolated fault checks exited 12 and the broken decision race exited
20. The pre-fix model retains the turn-running guard. Its isolated
`NeverParkWhileTurnStillRunning` check [correctly exited zero](lifecycle.md#checked-model-checkpoint).

The [designated repeat at 191b5fe](https://github.com/ticoteam/runner-rattle/actions/runs/52388513331/job/162047147634)
and [another run at fa97879](https://github.com/ticoteam/runner-rattle/actions/runs/52389151962/job/162049372082)
lost communication during the unit phase on their first attempts.
Neither interrupted job establishes a unit or optimized result.

The [b5e61e9 development inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52395124386)
has 1,427 partial links, 125 individual gaps, six unmapped cases and three
exclusions. It still covers 1,561 attributes with no extraction gaps.
The [storage diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52395124205/job/162069260910)
confirmed execution of the shared instruction conflict, adjacent draft,
clone replacement and initial history groups. The [complete b5e61e9 native check](https://github.com/ticoteam/runner-rattle/actions/runs/52395124224/job/162069638412)
passed all six phases with source ID `b2106b7bf08ad60f`. In each mode
1,217 links reached passing fixtures and 210 had no direct record. Both
model suites and their controls reproduced the earlier outcomes. This
is a single development result. The [managed Pi data](performance.md)
and the paired build study still use 28ceb1f.

## Imported fixture evidence after the freeze

The [0da703c source inventory](https://github.com/ticoteam/runner-rattle/actions/runs/52410547714)
counts 1,436 partial links, 116 individual gaps, six unmapped cases and
three fresh-install exclusions. It extracted all 1,561 test attributes.
These numbers include the proposed merge cases and describe source links
only. They do not change the 28ceb1f comparison.

The [call recorder](../tests/fixture_calls.py) adds 29 expected direct calls
per mode in 18 imported modules to `measurements/fixture-calls.jsonl`.
These cover the repository, state, isolation and afterwatch drivers.
A completed suite must include each expected call once. The evidence reader
requires all three step modes, all nine stop modes and both sweep checks
before it can mark the corresponding module as passed. A nonzero aggregated
afterwatch result counts as a failure even if it returned normally.
A missing call cannot inherit its parent process's success. Parent resource
measurements already include these calls. Their elapsed times must never
be added to the measured totals. Nested call evidence only establishes
execution of a mapped fixture, with no per-assertion equivalence claim.
