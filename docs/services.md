# Background work and readiness

The runner uses a single event loop for turns and background services. The loop polls outstanding hub requests separately and routes process events by a `svc-` child ID. A service can ask the supervisor to launch only a test fixture. A compute command is passed as one argument to the fake job. The runner never interprets that string as shell code.

The synthetic service driver accepts `--services` only with `TICO_SYNTHETIC=1` and a disposable working tree under the standard Linux temporary root. `tests/services/run.sh BINARY` creates private fixtures, exercises deterministic schedules, and runs the supervisor with a loopback HTTP server and fake children. No remote credential, repository, provider or service is needed.

## Configuration and operations

- The input object has `config`, `assignments` (an array of runner assignment rows) and `events`. Each output has `readiness` and one state per event. States include emitted actions, held assignments, restart holds and resident child count.
- `config.repos` maps bot names to relative fixture directories. Otherwise the reader looks in `projects_dir` for bot- and emp-prefixed names. It recognizes AGENTS.md and AGENT.md, preferring bot.yaml over employee.yaml. No machine-specific root is sent.
- `config.runtimes` maps provider IDs to synthetic installation, sign-in and capability results. Optional `profiles` select authentication per assignment and stay local. `config.grants` lists variable names per bot. `watcher_redactions` holds synthetic test markers. `side_jobs` and `close_assigned` opt into importer and Close simulations. `fake_docker` permits only the synthetic container branch.
- `beat` refreshes `compute_jobs` and importer hints. `tick` advances scheduling at `at_ms`. `answer` supplies the `id`, `tag`, HTTP status and body of a pending action. `in` and `exit` model the child supervisor. `close` changes job admission and `shutdown` signals children. In the integrated runner, the loopback client and supervisor supply these inputs.

## Evidence

Paths below refer to the reference runner's src directory. Local cases are in tests/services/cases.py. A diagnostic build exercises the shared syntax. The Rattle proof verdict and runtime results need their own verification.

| Reference area | Local evidence | Status |
| --- | --- | --- |
| jobs.rs, wire.rs | `jobs` persists the start before spawning. A second process recovers the assignment as interrupted and a third resends the same completion after a failed post. Other cases cover normal log and exit, memory limits, kill and cleanup. | Pending CI |
| watchers.rs | `watchers` covers quoted arguments, 30 second scans, timeouts, event validation, redaction, exclusive scheduling, onboarding and retry. `loopback` checks actual file rollback after a refused report. | Pending CI |
| sidejobs.rs | `side` covers importer filtering and push hints, disabling on 403, Close eligibility, failure reporting, retry and stop escalation. Mail and calendar remain server services. | Pending CI |
| readiness.rs, perbot.rs, declared_access.rs, mcp.rs | `readiness` covers profile separation, old file names, legacy Antigravity configuration, subscription override, drift, grant name reporting, MCP checks and deduplicated mail requests. | Pending CI |
| runner.rs | `loopback` launches the test supervisor, hub and runner and checks the fake job log and watcher report. | Pending CI |

The job journal uses an atomic rename and directory sync. Its idempotency keys are deterministic and assignment-specific. They differ from the reference UUID format. Time, memory and disk-pressure decisions use the logical clock and supplied usage samples. Real cgroups, Docker cleanup, job archives, repository checkout, stale-folder sweeping and real resource measurement are unsupported. Archive and checkout requests fail explicitly. The tests do not prove admission fairness or safety across independent runners that share a directory.

Watcher state rollback covers regular files in the state directory up to 1 MiB. It cannot restore changes outside that directory. Program execution is always via fake/watcher.py. Interpreter selection, permission bits, OS user separation and external grants are unverified. The synthetic clock uses a 2000 epoch in watcher reports. Side jobs never resolve live account keys. Readiness consumes synthetic profile, repository revision and publication data. Real probes, version-gated tool discovery, credential rejection caches, UI sessions, source updates, MCP network reachability and provider-side MCP injection need separate coverage. MCP metadata currently permits a smaller set of placeholder headers and scope fields than the reference. Worker timing and per-provider coverage are documented separately.
