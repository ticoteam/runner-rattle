# Flight and redaction

From 11:31 to 11:35 UTC on 2026-12-28, the provider worker implemented local flight records, summary rendering and synthetic grant masking. Run `python3 tests/flight/check.py BINARY` in the trusted CI workflow. The script makes its own temporary state, invokes `--flight` and reports fixed labels only. [Diagnostic run 52286609970](https://github.com/ticoteam/runner-rattle/actions/runs/52286609970) passed the common syntax checks. Native Rattle verification remains open.

| Reference | Scope | Test |
| --- | --- | --- |
| flight.rs | Version 1 timestamp envelope, final turn records, slow heartbeat and git thresholds, rotation at 10 MiB through four archives, opt out, report windows and median phase gaps | test_record, decimal_duration |
| redact.rs | Longest literal match, common-value exclusions, password component, URL, form, padded and unpadded base64, URL-safe base64, JSON and escaped Unicode forms | test_redaction, preserves_unicode_on_either_side |
| run_diagnostics.rs | Mask before taking the trailing 200 lines, up to 8192 bytes per line and 64 KiB overall. Retain all known masks across process reuse | test_redaction and tests/flight/diagnostics.py |
| state.rs diagnostics | Independent SQLite receipts for stderr and failed tools. Transient response retry and permanent refusal | tests/flight/diagnostics.py |

The recorder accepts cumulative elapsed milliseconds since claim on one scheduler thread. Repeated phases retain the first timestamp except for the last Claude result. Started maps to acknowledged, completed maps to model_done, and complete writes the row. Git records keep allowlisted verbs alone. The summary can read copied process samples and reports the maximum observed RSS and aggregate drops. It suppresses machine paths, raw errors and freeform record fields. Its clock is UTC.

## Claude timing records

At 17:02 UTC on 2026-12-28 I connected the synthetic Claude lifecycle to the recorder. A successful cold launch adds `claude_spawned`. The first accepted initialization and last accepted result supply `claude_init` and `claude_result`. The host samples the size of its private synthetic transcript before sending a prompt, including on reuse. An absent or inaccessible file gives zero. The record stores only the byte count.

The local turn row includes the first harness's warm flag and the total number of listed requests when known. The hub receives phases and the Claude transcript size under `run_timings`, with the warm flag and model call count gated separately by `run_timings_turn`. The cold cost cases in [prompts.py](../tests/providers/prompts.py) compare both records. [park.py](../tests/providers/park.py) checks a warm turn without another spawn. A deterministic unit case in [timings.rt](../src/engine/timings.rt) covers repeat initialization and final result ordering. These checks address synthetic files and scheduler marks. The timestamps reflect when the runner processed the corresponding action or event.

## Supervised diagnostics

At 12:21 UTC I added the synthetic diagnostic queue. [Diagnostic run 52294077479](https://github.com/ticoteam/runner-rattle/actions/runs/52294077479) exercised two jobs on one fake Pi child, successful and failed tool output, two exact masks, credential-shaped test labels, a 503 then successful retry of one stored revision, and a terminal 404 for failed tools. Only failure metadata and opaque exit reasons go to ordinary event and completion routes. The dedicated diagnostics endpoint gets scrubbed tails when `features.run_diagnostics` is enabled. Retention allows twenty failed tools per attempt. The command cap is 1000 characters. Each tool output tail retains at most 40 lines and 4096 bytes. Run `python3 tests/flight/diagnostics.py BINARY` under trusted CI.

At 15:46 UTC I moved Codex failed-tool selection behind the provider's turn and duplicate checks. The supervised fixture delivers a stale failure from an earlier turn, a successful command, two copies of a dynamic failure and a server result. Only accepted failures enter the queue. The parser keeps recognized output text up to six levels deep and omits opaque server arguments and patch bodies. A separate Claude unit scenario exercises exit status, edited file names and unknown results. These checks use synthetic descriptions. No command text is executed.

At 16:22 UTC I added UTF-16 little- and big-endian spellings of synthetic labels, including surrogate pairs. The supervisor decodes the bounded stderr tail as lossy UTF-8 before Rattle sees it. The matcher handles that decoded text and a one-character-per-byte form. The supervised fixture checks labels from the original and later turns in one child, retaining the surrounding words. A generated descendant inherits stderr and the fixture reaper removes it when its parent exits. This covers diagnostic delivery while a descriptor is inherited. It does not measure the reference reader's drain interval or establish raw-byte masking before decoding.

At 12:25 UTC I added a separate writer for engine telemetry, limited to 4096 pending rows, and a limit of 4096 active timelines. Every minute and at orderly shutdown, a sample captures active turns and drops, Linux RSS, and CPU time from the process and its waited-for children. CPU tick conversion targets x86-64 Linux. Direct `--flight` replay writes synchronously so a following summary sees all rows. The diagnostics script now checks the final sample and turn metadata.

## Remaining limits

[Diagnostic run 52294826736](https://github.com/ticoteam/runner-rattle/actions/runs/52294826736) passed shutdown and process counter checks. Checked Rattle verification remains open. A failed writer start falls back to synchronous writes. Saturation, abrupt crash recovery, resource figures for children of the external supervisor, all per-turn facts, richer git and heartbeat diagnostics and exact CLI wording remain open. Masking handles supplied values, selected encodings and a conservative set of private line patterns. Dynamic codes, UTF-16 byte streams, workspace rewrites and comprehensive recognition of unknown values are unverified or absent. Keep all examples synthetic.

## Provider stream capture

A synthetic claim may opt in with `config.capture_stream` set to `on`. The worker creates a private file for that attempt and records provider attachment, incoming and outgoing frames with elapsed milliseconds. The capture redacts configured synthetic masks in the raw text and decoded JSON. It reserves 100,000 bytes for omission notices beyond a 5,000,000 byte budget. A lost lease discards the trace. An ordinary finish submits it to the loopback capture endpoint once and removes the file. There is no durable retry for this diagnostic. On another opt-in attempt, ordinary single-link trace files older than seven days are eligible for removal.

[Stream fixtures](../tests/flight/stream.py) cover opt-in, redaction, the byte boundary and an endpoint refusal. [Pipe fixtures](../tests/pipes.py) check the separate provider record bound. Pipe decoding and the synthetic HTTP receiver are outside the proof boundary.

### Fault reporting

The pinned [Rattle panic API](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/src/panic.rt) aborts on panic. A surviving heartbeat in the same process cannot be assumed. The [hook](../src/engine/faults.rt) attempts to save a private line number and relative source name before passing control to the prior hook. Anything outside the allowed source tree loses both fields. On restart or at a surviving heartbeat, at most five records can be sent to the synthetic hub. Repeats are suppressed for one hour in that reporting process. No suppression history persists across a second restart. This is best effort. File I/O in an abort path may fail, and an old hub can refuse the batch. The synthetic [outage check](../tests/outage.py) seeds surviving records. It does not establish hook execution under a real Rattle panic.

The readiness log retains the last 50 selected HTTP failures using UTC seconds, static operation names and numeric status only. This covers a subset of the reference log. It omits provider messages and user text.

D42 adds a per-host mask set. Ordinary grants retain the existing eligibility test. A synthetic login can also supply a non-multiline value of four or more characters. A synthetic code is an ASCII digit string at least six digits long. Codes apply only to complete ASCII digit runs in text. The newest 32 distinct codes are retained, including across warm reuse. Pattern preparation now happens at setup or adoption instead of every text field. Capture decodes JSON before masking text, preserving native numbers and booleans, and masks unparsed lines as text. The SQLite claim excludes the mask declarations. The generated tests do not establish coverage of every path containing the same data, browser-wide broadcasts, a value split across separate provider frames, or binary data.

D79 expands synthetic redaction. Exact matches still apply to ordinary output. Process sweep descriptions additionally mask common credential forms. Diagnostics retain their conservative whole-line filter and scrub recognizable forms in the remaining lines. The Git diagnostic replay selects up to three distinct useful lines after masking. Actual supervisor Git failures still report a command and exit code only. Raw UTF-16 matching is unit coverage only. Process stderr reaches Rattle after decoding. The tests exercise generated values only.

D116 builds an index on first use. Clones share the prepared index until their local labels change. A 4096-bit filter checks four-byte prefixes before a binary search. Short forms or excessive comparison work trigger a fresh Knuth–Morris–Pratt search per spelling. The result covers the union of all overlapping matches. The reference uses leftmost-longest matching. The unit memory check counts the two index arrays on x86-64, excluding spellings, temporary ranges and allocator overhead. It gives no bound on total memory or runtime. The [independent comparison](../tests/flight/matcher.py) exercises generated encodings, repetitive input and near misses. Browser field selection remains unit-only. Cross-frame matching, a process-wide registry and workspace rewriting remain open.

### Failed rotation and live Git calls

D105 rotates before an append would exceed 10 MiB. A blocked slot or refused
rename drops the incoming record. Direct tests inspect history before and after
repeated failures and recovery. The runner times synchronous supervisor Git
requests and passes only an allowlisted verb, duration and success flag to the
scheduler. A fixed 64-entry buffer with no destructor keeps those scalars until
the next scheduler pass. Further observations contribute to the recorder drop
count. The managed checkout timeout test requires a failed worktree observation.
No command arguments, working directories or errors enter the record. This
intentionally omits the reference's folder name. A crash can lose pending rows.
