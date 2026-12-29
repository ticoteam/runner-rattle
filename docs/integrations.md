# Optional integrations

The provider worker traced these call sites from 11:35 UTC on 2026-12-28. Run `python3 tests/integrations/check.py BINARY` on the trusted worker. Its synthetic requests go through `--integrations` and `--provider`. [Diagnostic run 52287284260](https://github.com/ticoteam/runner-rattle/actions/runs/52287284260) passed the initial five cases. The fake browser uses in-memory events, and the search observer sees supplied process records only. These checks cannot validate an actual desktop, browser or process tree.

| Pinned caller and contract | Implementation | Test and gap |
| --- | --- | --- |
| main.rs browser startup, runner.rs heartbeat, browser/host.rs and verbs.rs | integrations/browser.rt | browser tests profile validity, page navigation, stale element references, 15 minute idle expiry and 8 open profiles. No Chrome, DevTools, live page script, login, clipboard, screenshot, transfer or account handling. |
| main.rs screen status, runner.rs readiness, env.rs turn display | integrations.rt | screen tests local override, cloud default, explicit off, 1440 by 900 synthetic display and control admission. No Xvfb, x11vnc, websocket stream, socket allocation or input. |
| runner.rs background searches::run_loop | integrations/searches.rt | search tests two samples at least 20 seconds apart with 20 percent IO pressure, by-turn ancestry, search scopes, shallow exemptions, recycled PID and zombies. TERM is a candidate record only. No process enumeration, signal or live pressure polling. |
| execute/turn.rs gateway handoff and admission, env.rs scoped tool leases and browser exit | integrations/relays.rt | relays tests pause, resume, release, stale generation, isolation, method, route, port and redirect filters. Traffic stays on a loopback fixture. No credential handling, tunnel or model calls. |
| mcp.rs provider projection and hosts/{codex,claude,pi}.rs | providers/mcp.rt | prepare tests environment placeholders in Codex configuration, Claude arguments, Pi deferred descriptors and remote rejection. Pi descriptor persistence and project MCP merging require further work. The fake ACP session deliberately starts without MCP endpoints. |
| runner.rs relays::poll | separate synthetic service controls | No login, token refresh, credential import, package installation or owner account interaction. |

## Fixture inputs

The config's `synthetic_integrations` holds explicit test endpoints. The claim's `integrations` object selects features. The scheduler merges prepared MCP rows with assignment rows. A server must use HTTP on 127.0.0.1 with an unprivileged port and a simple path. No operator environment or provider settings are inspected. The preparation result also carries placeholder environment entries and problem codes for the test boundary. Actual injection and failure handling need separate supervisor coverage.

The service worker added scheduled browser and screen fixtures at about 13:06 UTC. [Service coverage](services.md) describes the loopback paths and remaining gaps. `tests/services/optional.py` includes synthetic display occupancy, stale lock and listener observations, explicit display selection and acquired turn labels. Fixture observations never inspect the host's processes, sockets or display. The only per-turn display information a fake provider receives is the numeric `TICO_FIXTURE_DISPLAY` label.

The browser fixture supplies named pages and commands. Only role labels, generated references and page numbers return to the caller. The search fixture supplies a workspace, runner PID and a timeline of process records. Relay calls use a synthetic generation number and simulated status and body chunks, reporting only byte counts. Screen control requires both a fixture authorization flag and a control session. These flags stand for the hub's decision in tests and are unsuitable as access control in production.

At 11:42 UTC I added an explicit `fixture_handoff` path gated on `TICO_SYNTHETIC=1`. The fixture must name a bare HTTP origin on 127.0.0.1 with an unprivileged port. Accepted calls POST only the relay kind, generation and permitted route or port to the fixed `/api/v2/fixture-relay` path. A temporary HTTP server checks requests and returns UTF-8 chunks, a redirect or a 503. The runner counts chunk bytes and refuses redirects. It never forwards caller-supplied headers, prompts or destinations.

[Diagnostic run 52288957561](https://github.com/ticoteam/runner-rattle/actions/runs/52288957561) passed the loopback relay handoff and revocation checks.

The single-user cloud fixture uses a generated cloud-fixture/cloud-machine.json and a synthetic expected user and UID. A matching regular file and parent must have that owner and deny group and other writes. The fixture limits the marker to 4 KiB, rejects hard links and checks the file each time. The reference caches a system marker. Tests exercise the screen default, explicit override and a local gateway preparation decision. The decision does not change OS identity, process privileges or relay authorization.

### Generated browser profiles

Opening a synthetic browser accepts a launch description, supplied as
`synthetic_integrations.browser_launch` in the managed fixture. Linux
profiles get owner-only XDG folders. The fixture writes clean-exit markers
without resetting startup choices. The CLI also projects display, headless,
pipe and loopback proxy arguments and parses generated version text.
Profiles and paths remain local to a generated test directory. No browser
starts or connects. Automation suppression, disabling the sandbox, desktop
profile discovery and adoption of external processes are outside this fixture.

Before preparing Preferences, the [launch fixture](../tests/integrations/launch.py)
checks the generated profile's SingletonLock. Only `host-PID` and
`fixture-PID` links naming this non-browser process or a PID missing
from the worker's procfs are eligible. The runner never signals a PID
read from disk. It refuses ambiguous owners or ordinary files and checks
the link identities before unlinking the socket, cookie and finally the
lock. This assumes a private cooperating fixture directory. The checks
and unlinks are separate operations. Unlike the reference, a live browser
holding an old profile is left alone.

### Managed browser process lifetime

The scheduled service accepts `synthetic_browser_process` alongside
`synthetic_browser`. The [profile controller](../src/services/optional/profiles.rt)
uses the existing supervised `fake/tool.py` fixture with a browser label,
profile and generated launch arguments. A ready line establishes the
open result. An exit removes that generation's page, and a close report
waits for its process tree to exit. A pending open that expires discards
its page and signals cleanup. Later commands on that profile wait for the
exit receipt. Idle expiry, eviction and shutdown also request cleanup.

The [Linux process fixture](../tests/services/profile_process.py) observes
the process group and checks leader loss, launch failure, close, reopen
and shutdown with a detached helper. [Service replay](../tests/services/optional.py)
checks the timeout, stale receipt and 15-minute expiry. These cases use
real process supervision with an in-memory page model. The child handles
no DOM data, network operations or account state. It uses a line on
standard output for readiness, without the browser's DevTools handshake.

### Browser transport fixture

An optional `cdp` object in a synthetic browser request exercises numbered
NUL-terminated JSON requests on split in-memory channels. The caller handles
reads while waiting. Test cases cover message boundaries at 3 MiB, lookup by
ID, unexpected replies and events, failed sends, timeouts and reader shutdown.
The page model executes fixture methods. There is no external browser,
DevTools attach, detach, OS pipe or background reader in this path.

### Synthetic outlines and downloads

The [page-file cases](../tests/integrations/page_files.py) use supplied
outlines, numbered references and a 30,000-byte text bound. Optional launch
settings enable downloads from generated elements in the disposable profile.
Reopening moves old files aside. Only a finished, readable local file up to
50 MB can be reported. The scheduled command keeps its place for up to
20 seconds while a partial file exists and leaves other profiles runnable.
On timeout an older completed file may be used. The in-memory CDP fixture
answers pending immediately. No browser, DOM traversal, network download or
upload of file bytes to the hub is involved.

### Simulated model responses

The local model listener accepts an optional sequence of open frames in
the synthetic relay answer. It skips at most 32 initial ping or pong
markers and requires a positive acknowledgment before returning success.
Ordinary replies without a simulated transport retain the existing
behavior. Invalid acknowledgments and stale replies return the fixed
offline response without forwarding metadata.

The follow-up to the [pinned header test](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/model_exit/tests.rs#L487)
checks nine allowed fields through a synthetic 429 reply. The listener
constructs framing locally, excludes ambiguous keys and bounds accepted
values. Request IDs must be synthetic labels beginning with req-. Turn
state is a fixed example. The same managed test keeps the original failed
inference and confirms that three later auxiliary requests leave it
interrupted. The new checks await execution. They do not use a real
WebSocket, forward model data or implement upstream streaming.
