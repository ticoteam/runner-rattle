# Synthetic load, performance and admission

The [health controller](../src/health.rt) accepts ordered fixture samples in `synthetic_health.samples`. Its clock starts at the supplied Unix epoch and advances by elapsed runner milliseconds multiplied by `clock_scale`, one by default. The separate `--health` stream consumes explicit sample timestamps for deterministic edge cases. The physical machine's aggregate capacity estimate is independent of these samples.

The hourly idle report starts after a minute. Only names present in consecutive busy samples are reported. The controller combines the busiest CPU and resident memory observations for a process name, skips fresh processes and turn CLIs, normalizes container sizes, sorts and caps the report at fifty. Empty samples clear previous names. Linux samples assume 100 ticks per second and 4 KiB pages. CPU deltas match pid and process start time. Host and cgroup scopes are distinguished. Only names and aggregate counters cross the fixture boundary.

On a heartbeat enabling performance, the first reading establishes a baseline. A report can contain ten one-minute samples. A transient failure keeps the backlog. HTTP 409 or 422 clears it, and a missing endpoint suppresses traffic and clears baselines for ten minutes. Server support and performance must both be enabled for start and completion load snapshots.

Fresh Linux allocation waits at 85 percent memory until below 80, or at memory pressure 10 until below 5. A place is released with a detailed wait reason, falling back to the generic pre-start reason on 422. The runner keeps the lease. An acknowledged fallback waits locally without sending another start. Measurements come from [explicit inputs](../tests/health.py). A scaled sample clock shortens the hourly test. The normal lease, retry and admission clocks still use elapsed time.

[068920d](https://github.com/ticoteam/runner-rattle/actions/runs/52297170207) and [12aa98c](https://github.com/ticoteam/runner-rattle/actions/runs/52298611040) passed the health cases in the syntax diagnostic. Neither full run was green. Live process and container discovery, non-Linux counters and changing real resource pressure remain outside this experiment. CI resource accounting for the runner itself uses actual process counters and is documented separately in [performance](performance.md).

The [pressure cases](../tests/pressure.py) change the synthetic readings on the elapsed clock. They observe actual POSTs and synthetic CLI launch times. A legacy job receives a stop on renewal. A pending place request crosses into high pressure, an allocated Codex thread finishes preparation under pressure and a fallback must wait for recovery without a second start. Each case runs in its own temporary root.

The held-primary cases count actual synthetic child launches. The pinned Pi host's start method marks it up before a process exists. A held Claude login selects Pi, which allocates after start acknowledgement. A second case selects Codex and delays its thread response so an allocated process faces high memory before acknowledgement. Both must keep their place and finish without launching Claude.

On a sample with platform `macos`, the optional `mac` object supplies
`ps`, `vm_stat`, `memsize` and `swapusage` text. Process time is converted
to milliseconds, RSS and memory to bytes. CPU counters lack a process start
time, so a reused PID can be ambiguous. [The fixture](../tests/services/mac_metrics.py)
covers counter decreases, page sizes, missing readings, swap units, and
process grouping through the same controller. It runs on Linux and does
not establish macOS host support.
