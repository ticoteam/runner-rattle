# Flight and redaction

From 11:31 to 11:35 UTC on 2026-12-28, the provider worker implemented local flight records, summary rendering and synthetic grant masking. Run `python3 tests/flight/check.py BINARY` in the trusted CI workflow. The script makes its own temporary state, invokes `--flight` and reports fixed labels only. [Diagnostic run 52286609970](https://github.com/ticoteam/runner-rattle/actions/runs/52286609970) passed the common syntax checks. Native Rattle verification remains open.

| Reference | Scope | Test |
| --- | --- | --- |
| flight.rs | Version 1 timestamp envelope, final turn records, slow heartbeat and git thresholds, rotation at 10 MiB through four archives, opt out, report windows and median phase gaps | test_record, decimal_duration |
| redact.rs | Longest literal match, common-value exclusions, password component, URL, form, padded and unpadded base64, URL-safe base64, JSON and escaped Unicode forms | test_redaction, preserves_unicode_on_either_side |
| run_diagnostics.rs | Mask before taking the trailing 200 lines, up to 8192 bytes per line and 64 KiB overall | test_redaction |

The recorder accepts cumulative elapsed milliseconds since claim on one scheduler thread. Repeated phases retain the first timestamp except for the last Claude result. Started maps to acknowledged, completed maps to model_done, and complete writes the row. Git records keep allowlisted verbs alone. The summary can read copied process samples and reports the maximum observed RSS and aggregate drops. It suppresses machine paths, raw errors and freeform record fields. Its clock is UTC.

A single owner records up to 4096 active timelines. Writes are synchronous and best effort. The reference uses a bounded writer thread. This implementation still needs nonblocking output, drop accounting, process sampling, all per-turn facts, bot and status fields, richer git and heartbeat diagnostics, record-on-exit recovery, and exact CLI wording. It does not scan the filesystem or change Git history. The redactor handles provided values and selected representations. Dynamic code masking, credential-shape recognition, UTF-16 byte streams and workspace rewrites are unverified or absent. No real credentials or private logs should be used.
