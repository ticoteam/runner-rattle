# Runner Rattle

An independent, development-only implementation of the [Tico runner contract](https://github.com/ticoteam/tico/tree/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs) for x86-64 Linux. The target language is [Anthropic Rattle](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56). **Experimental and incomplete.** Use disposable synthetic fixtures only. Do not install, release, enroll or deploy this program.

The Rattle scheduler in [src/engine.rt](src/engine.rt) owns admission, lease renewal, host handoff and completion. It drives a loopback HTTP client, per-attempt journals and the four [provider protocols](docs/providers.md). The supervisor can start a fixed set of fake programs and run local Git operations in a private temporary workspace. It never resolves a real provider from PATH. All subprocess behavior, the OS and the external test harness are outside application proof coverage.

## Evidence

The [28ceb1f measurement candidate](https://github.com/ticoteam/runner-rattle/actions/runs/52387324325)
and [an additional run at e733fb8](https://github.com/ticoteam/runner-rattle/actions/runs/52389704934)
passed checked builds, proofs, units and both application suites. They
used identical application and test inputs. Each build mode linked 1,210
reference rows to passing fixtures. That count allows partial scenarios
and shared fixtures. [Coverage and remaining gaps](docs/coverage.md)
records the missing evidence and interrupted attempts separately.
The [external components](docs/processes.md)
include a Python supervisor, SQLite bridge and C process reaper.

| Question | Where to look |
| --- | --- |
| What has run and what remains unknown? | [Development log](docs/development.md) and [inventory methodology](docs/coverage.md) |
| What does the runner offer the hub? | [Ordered capabilities, gates, exercise paths and gaps](docs/capabilities.md) |
| What did the external process helpers cost? | [Resource accounting and concurrent child measurements](docs/performance.md) |
| Which contracts and tests define parity? | [Comparison](COMPARISON.md), [wire evidence](docs/wire.md), [lifecycle models](docs/lifecycle.md) and [delivery](docs/delivery.md) |
| Where are the proof obligations and fixture boundaries? | [Proofs](docs/proofs.md), [Linux process control](docs/processes.md), [health](docs/health.md), [isolation](docs/isolation.md) and [background work](docs/afterwatch.md) |
| What is supported in this environment? | [Manifests](docs/manifest.md), [turns](docs/turn.md), [worktrees](docs/worktrees.md), [services](docs/services.md) and [flight diagnostics](docs/flight.md) |
| Which jobs count as Rattle evidence? | Only a completed **Checked Rattle builds, proofs and functional tests** job and corresponding checked benchmark runs. Graph resolution, skipped jobs and rustc diagnostics establish no Rattle verdict. |

## Reproducing the development checks

Use only trusted pushes on the assigned branch. The public workflows have read-only repository access and run on standard GitHub-hosted ubuntu-24.04 workers. No pull request or fork event runs this code. Keep all builds, suites, lint and performance work off the Mac.

1. [Bootstrap](.github/workflows/bootstrap.yml) checks out the pinned compiler, builds AnTT and the self-hosting compilers, then compares stages four and five. Each job passes only its stage directory through a branch-scoped cache. After a reference-stage checkpoint, re-run failed jobs to resume the saved work. The compiler build itself is trusted.
2. [Checked CI](.github/workflows/checked.yml) resolves the external Bazel module and looks up the final compiler cache. On a hit it builds the debug executable, runs the Rattle test harness, executes the synthetic checks, builds at O3 and repeats the synthetic checks. On a miss it reports graph only. A trusted source push after bootstrap schedules a new check.
3. [Dialect diagnostics](.github/workflows/diagnostics.yml) temporarily export the Rust-compatible syntax to a disposable folder and erase Rattle proof clauses for rustc. This catches some ordinary syntax and runtime errors during bootstrap. Never use that binary to report a Rattle time, proof or benchmark.
4. [Inventory](.github/workflows/inventory.yml) reads the pinned public tree and emits declaration, test, platform, CLI and omission ledgers. Candidate mappings need individual review. The workflow does not execute the reference runner.

The [synthetic tests](ci/test.sh) prepare temporary homes, fake children and a local hub on ephemeral ports. The development CLI is exercised through [supervisor.py](supervisor.py). The synthetic registration endpoint is deliberately restricted to a fixture code and fixed dummy token. Existing configurations and upgrade paths remain unsupported.

## Proof boundary

Application sources use Rattle's Rust dialect with explicit Rattle contracts on selected decisions. The [language guide](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/GUIDE.md) describes the difference between a safety verdict and a functional postcondition. Checking the entire crate still leaves liveness, scheduling fairness, storage durability, remote semantics and process effects to separate tests. The [upstream threat model](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/THREAT_MODEL.md) applies. See [NOTICE](NOTICE) and [LICENSE](LICENSE) for the public protocol text.
