# Upload retry timing edit

This is the maintenance edit in item 5 of the [comparison plan](../COMPARISON.md). A fresh agent made it after the baseline freeze, on top of `1b85743`.

The worker ran no local checks. The [hosted diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52360665470/job/161951497526) for `a9ae845` measured shortest gaps of 1.006 s by default, 0.206 s at 200 ms and 2.506 s at 2,500 ms. All 14 invalid cases and restart replay passed. The [core diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52360665470/job/161951497443) passed deterministic deadlines. The [checked application suite](https://github.com/ticoteam/runner-rattle/actions/runs/52360665486/job/161951936351) passed at 19:09:07 UTC. Its checkpoint records 943.463 wall seconds, 123.297 CPU seconds and 112,956 KiB maximum single-process RSS. The included config-retry phase took 31.818 wall seconds and 1.973 CPU seconds with 22,684 KiB maximum single-process RSS. Both exit codes were zero. Unit and optimized outcomes are separate. A [later proof build](https://github.com/ticoteam/runner-rattle/actions/runs/52363385799/job/161961208702) accepted the two new retry predicates outside this exercise.

## Setting

`upload_retry_ms` is an optional field in the development runner's config. It sets how long an attempt waits after a failed event or completion upload before sending again.

| Value | Result |
| --- | --- |
| Absent | 1,000 ms, as before |
| Whole number from 50 to 60000 | That many milliseconds |
| Anything else, including `null`, strings, fractions, exponents, negatives and zero | `run` exits with status 1 and names the field and range |

The 50 ms floor matches the shortest upload window and prevents a tight loop against a failing hub. The 60 second ceiling is a choice made for this edit. The reference has no such setting and fixes the delay at one second in [`Pacer::posted`](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/upload_pace.rs#L317-L324).

The runner reads the setting once at startup, under the registration lock and before recovery opens any saved attempt. A change needs a restart. Other commands, including `status` and `doctor`, do not check it.

## Change

* `src/delivery.rt` validates the field and stores the delay in `Load`, the delivery state every upload in the process already shares. `Outbox::reply` uses it to set the retry deadline.
* `src/engine.rt` reads the setting and builds that `Load`.
* `src/delivery/checks.rt` adds the deterministic checks below.

`Load::new()` still means one second, so existing tests and the pacing workload keep their timing. Worker construction, the CLI, the journal format and the proved deadline functions in `src/delivery/bounds.rt` are unchanged.

The pacing window, the one-second row age limit, the idle interval and the delays for starts, claims, heartbeats, inputs, accounts, artifacts and background notices keep their own constants. Immediate resends after a 413 split or a 422 compatibility downgrade still skip the wait.

## Tests

`retry_config` and `retry_delay` run inside the existing delivery self-test:

* The default, both limits, and 15 rejected values.
* Exact deadlines at the default, 50 ms and 2,500 ms after 503, a lost connection and 429, including forced passes.
* Identical keys and bodies on every event and completion retry, with later rows waiting.
* An unchanged pacing deadline after success.

[`tests/delivery/config_retry.py`](../tests/delivery/config_retry.py) drives the supervisor and runner with a fake provider and a loopback hub:

* **Timing:** with the field absent, at 200 ms and at 2,500 ms, the first event request and the completion each get a 503, a committed but unanswered request, and another 503 before success. All four requests must match in key and bytes. Accepted rows must be complete, in order and from one provider launch.
* **Unrelated delay:** one failed start request must still wait about a second.
* **Invalid settings:** 14 raw JSON values must fail before any hub request and leave the config unchanged.
* **Restart:** a 60 second delay must not hold up shutdown. An invalid setting must leave the saved journal unchanged. Removing the field must then deliver the same completion key and bytes.

Run it on a hosted Linux worker with `python3 tests/delivery/config_retry.py RUNNER`. Timing checks bound the shortest gap from both sides, because a busy worker can only lengthen a gap.

## Limitations

* The deadline is held in memory. A restarted runner sends pending uploads immediately, as it did before.
* Shutdown still allows about two seconds for final uploads. A longer delay leaves the upload in the journal for the next start.
* A long delay keeps a finished attempt pending for longer while the hub is failing. A short one sends more requests. There is no backoff or jitter.
* The range check has runtime tests and no proof contract.

## Method and language notes

The author read the delivery, engine, transport and CLI sources, the existing restart and outage tests, and the pinned reference pacer, then made one implementation pass. Review of the new test replaced a heartbeat timing check with the start retry, because other events can legitimately bring a heartbeat forward.

* `Json::number()` returns zero for a missing, malformed or fractional value. The validator matches the raw number instead, so a bad value cannot pass as a number.
* The microsecond conversion uses `saturating_mul`, following nearby code, although the range check already rules out overflow.
* No compiler feedback was available, so there is no diagnostic quality to report.

## Measurements

| Measure | Value |
| --- | --- |
| Start | 2026-12-28T18:37:51Z, first recorded clock reading |
| Finish | 2026-12-28T18:40:30Z, source and notes complete |
| Agents | One fresh Opus 5.6 medium worker, no delegation. Lead reviewed and registered the test. |
| Human interventions | None during the edit |
| Elapsed | 159 s between worker readings, about 170 s from dispatch to handoff |
| Provider usage through handoff | 26 uncached input, 144,056 cache writes, 1,377,628 cache reads, 20,117 output |
| Provider usage through final response | 28 uncached input, 144,921 cache writes, 1,539,092 cache reads, 20,621 output |
| Cost | Unknown |
| Compile, proof, test and regression results | Original proof build, checked application and suite passed. The host disconnected during the unit step. The separate recovery below passed both modes. |

The [separate recovery run](https://github.com/ticoteam/runner-rattle/actions/runs/52375969444/job/162003957365)
checked the isolated application and fixtures at a9ae845. Driver 93d682c used
the observer from 0c862b5 to run both proof targets and force the unit test
with one Bazel job. All five phases exited zero. Times are seconds. RSS is
the maximum single-process reading in KiB.

| Recovery phase | Wall | CPU | RSS |
| --- | ---: | ---: | ---: |
| Checked application build | 840.820 | 2327.308 | 7,841,876 |
| Checked suite | 962.407 | 173.262 | 112,900 |
| Combined proofs and unit | 447.346 | 1481.031 | 13,166,276 |
| Optimized build | 770.061 | 2772.217 | 9,056,280 |
| Optimized suite | 963.870 | 174.591 | 113,700 |

Within those suites, config-retry took 31.932 and 31.927 seconds respectively.
The unit executable took 0.5 seconds. The action query showed two distinct
RattleTheorem outputs in the same k8-fastbuild configuration,
`runner.tests.theorem` and `runner.tests.linked-theorem`. The elapsed times
alone cannot identify the cause of the original host disconnect.

The [later optimized regression](https://github.com/ticoteam/runner-rattle/actions/runs/52370572090/job/161985759530)
at 8f8e23b involved the unrelated start-request timing assertion. That job
did not record the actual gap. The development follow-up at 28ceb1f starts
the retry clock on receipt of a failure, adds a delayed response and reports
the observed gap. This change is outside the isolated maintenance cohort.

The coordinator counted each provider message once, 13 at handoff and
14 by 18:40:41 UTC. The final total of 165,570 excluding reads or 1,704,662
including reads is already in team usage. The two earlier maintenance
exercises used Astra workers. Model, tokenizer and assignment timing differ,
so a difference in these figures cannot be attributed to language alone.
