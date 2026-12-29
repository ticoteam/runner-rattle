# Runner wire evidence

## D6 on 2026-12-28

[8c20ea7, wire diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52301888586/job/161750550584) passed in the temporary rustc projection. The [offline check](../tests/contract.py) covered the keywords in [requests.json](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/contracts/runner/requests.json) and [wire.json](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/contracts/runner/wire.json). The hosted image's Draft 2020-12 validator provided an independent check. [The fixture](../tests/wire.py) ran 42 current and retained replies through the application reader. Only current fixtures use today's schema. Nineteen negative outbound cases exercise required, nullable and omitted fields, additional properties, enum values, bounds, waiting reasons and event payload shapes. Twelve malformed replies exercise known field validation. A new event kind is accepted by the consumer.

| Actual traffic | Requests or connections | Observation |
| --- | ---: | --- |
| Heartbeat | 2 | Advertised capacity and negotiated capabilities |
| Claim | 97 | Six assignments, remaining requests idle |
| Runner events | 1 | SSE ready, recorded work frame and synthetic wakes |
| Start place | 14 | Includes initial, host, thread and final checks as applicable |
| Started | 8 | One lost reply, one explicit refusal, six accepted starts |
| Renew | 62 | Held and queued attempts both renewed |
| Events | 13 | Deduplicated by sequence, contiguous through last_seq |
| Complete | 6 | Exactly six distinct completed attempts |

The recorded fresh attempt has a 180-second reservation and no thread ID. The fixture varies its synthetic provider, message and identity. The first Pi turn filled the routine slot. Losing a start response preserved both the idempotency key and the request bytes. The second Pi turn's claim was 30.156 seconds old at its next ask. A warm Pi child reused its process and thread after an explicit start_wait and key suffix. A limited Pi turn finished on Claude without another start. A cold Codex process allocated before thread selection and supplied its own thread ID. No prompt was accepted before acknowledgement. A cold Claude turn kept its claim through thread preparation and launched after acknowledgement.

[Reference admission](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/execute/start.rs#L191) distinguishes the check before allocation from a kept grant. [The execution path](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/execute/turn.rs#L568) performs separate host and thread checks for eager runtimes. The [scheduler](../src/engine/admission.rt) tracks those stages and the time the request was sent. Explicit refusal releases the local place. An ambiguous response retains its keyed request. The provider may generate internal completion events. Ordinary completion is represented by the separate completion request. A terminal failed turn produces an error event. A confirmed interruption produces a diagnostic.

These counts cover one synthetic schedule. Repeated runs can vary wake, polling, batching and renewal counts. Full-schema validation belongs to the test hub. Production credentials, remote transports, live CLIs, the complete matrix of optional features, all provider-specific recovery transitions and a checked compiler verdict remain outside this result. The warm Pi exercise tests the fixture keeper. Real keeper policy and native thread update cases need their own checks.
