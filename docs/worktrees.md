# Worktrees and temporary personal rooms

The implementation in [worktrees.rt](../src/worktrees.rt) uses only generated local repositories under a private temporary root. The [supervisor](../supervisor.py) executes constrained Git subprocesses. The reference surfaces are [worktrees.rs](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/worktrees.rs), [its CLI](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/worktrees/cli.rs) and [sessions.rs](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/sessions.rs).

Only run `python3 tests/worktrees/run.py "$binary"` on a trusted GitHub-hosted ubuntu-24.04 x64 workflow. The fixture creates a private temporary root, an isolated Git environment and a repository with one synthetic commit. It never contacts an upstream. The [hosted shared-syntax diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52286609970) passed its worktree, credential and personal room cases. This result applies only to that revision. Checked Rattle outcomes remain unknown.

## Coverage and gaps

| Behavior | Test or inspection point | Limit |
| --- | --- | --- |
| add, attach, setup, task and repository lookup | run.py registers a checkout, repeats add, attaches a manually created checkout and retries failed setup. | Local markers stand in for hub registration and canonical IDs. Setup is limited to verifying tracked files. Arbitrary commands are refused. |
| Workspace assignment | assigned resolves the verified task checkout, configured bot base or project root. | A single workspace lock serializes registry operations. The caller supplies busy-task state. Full session lane fairness and upstream branch synchronization remain open. |
| Paths and registration | run.py checks traversal, symlink, reserved directory, branch expansion, task ownership, changed branch, missing files and a concurrent lock. | The registry compares the base device and inode, Git registration, common directory and branch. Component checks assume trusted synthetic inputs. No descriptor-based adversarial race guarantee is claimed. |
| Cleanup and restoration | run.py checks reopened and busy tasks, dirty state including hidden index edits, kept ignored data, generated files, a nested Git directory, unpushed commits, clean removal and restoration from a checked local ref. | Local default HEAD is the preservation baseline. Dirty trees, merges and distinct histories are kept. Remote backups, auto-commits, remote WIP branches, merge reconstruction, scratch reclamation and retired-repository recovery remain open. |
| Personal claim | run.py verifies separate room paths, stable reuse after disposal, committed-only content, no remote, independent Git objects, rejection of conflicting ownership and retention of a substituted directory. | Local cloning uses no hard links. Empty synthetic rooms are supported when no base is configured. No optimization cache, kept process, separate UID or operating-system sandbox is provided. sweep_personal is startup-only and requires an exclusive runner lease. |
| Git credential helper | run.py uses a synthetic HTTPS request to git.runner.invalid with explicit fixture opt-in, rejects other paths, hosts and verbs. | Only one reserved fixture path can receive fixed dummy values. External credential and socket operations remain excluded. |

State lives outside the checkout. A synced temporary marker is renamed into place and the containing directory is synchronized. Registration records the expected base, branch and commit before invoking Git. Interrupted setup can resume from the checkout-ready state. Removal rereads the task status and keeps unrelated data when ownership is ambiguous. The fixture controls the simulated free-space reading, task status and busy flag. These controls do not establish full disk-pressure or concurrent process parity.

When synthetic file publication is enabled, the task, room and scheduled disk cleanup paths also check the artifact ledger immediately before removal. An unfinished entry or unreadable ledger keeps the affected checkout. Room cleanup can defer until the next registration startup. The test covers malformed metadata, pending uploads and reports, completed records and a sibling path with a similar name. This guard was added around 13:02 UTC on 2026-12-28.

## Scheduled maintenance

The engine opts in through synthetic_worktree_links. A local link ID maps to the expected bot, task ID, repository selector, relative path and branch. The manager reads runners/me/worktrees on the loopback hub and takes worktree_actions from successful heartbeats. A parked provider or pending claim blocks all maintenance. Preparation, restoration and backup require idle workers. During a turn an explicit removal may proceed for a different task if the target has no overlap with a worker's task ID, session root, lane or working directory. Held actions are checked against a fresh listing once the runner is idle. [The live-turn fixture](../tests/worktrees/turns.py) holds one synthetic PI provider open with distinct task, session and lane IDs, then releases it after an unrelated link has been removed. The fixture combines these conditions in one claim and does not establish general scheduling fairness.

A closed task cannot be prepared. Removal requires closure in the hub list and a local closure check before Git. A cleanup generation must match the listed request. Ordinary failed actions wait five minutes with exponential growth capped at six hours. Reports contain the approved link ID, state, branch and inspection details. Open releases use the separate retention path below.

With synthetic_backup enabled, an unpublished commit may be recorded in a local refs/rattle/wip ref under the shared repository gate. The conditional update accepts the last saved revision, an older ancestor on first adoption or a missing ref. A changed ref after adoption or a symbolic ref causes refusal. A missing local branch can be restored only when the backup still matches its saved revision. This protects committed history within the local fixture. It gives no remote or cloud durability.

[Copy retries](../tests/worktrees/copy_retry.py) exercise a five-minute wait after success or timeout and one hour after other failures. The runner reads the previous attempt from the linked worktree's Git administration directory and refuses unreadable or malformed evidence. If a write fails, the wait survives only in memory. The test ages generated records and holds Git on an empty input pipe through its real deadline.

D118 lets eight conditional local writes proceed outside the scheduler. It snapshots the registered checkout, retains a handle to its Git administration directory and checks registration, directory identity and the resulting ref before attaching success. The supervisor starts and reaps the individual Git processes. Its normal limit is 30 seconds plus shutdown grace. The pin gives a remote copy 60 seconds. The [overlap cases](../tests/worktrees/copy_overlap.py) hold one update through a removal and nine updates through five-second test deadlines. Setup and final inspection still run synchronously. A late update can leave an unreported local ref. External writers racing these checks and supervisor process effects are outside the proof boundary.

The heartbeat projects the pinned WorktreeStatus fields. Local setup and Git operation flags stay in the registry. Dirty files are counted from porcelain records, with one count per rename or copy. A successful automatic backup reports the revision in backed_up. A failure keeps a fixed backup_error description until success or the commits reach the base.

The later [maintenance fixture](../tests/worktrees/maintenance.py) closes a task while its synthetic review branch lacks a commit. With prs_finished explicitly false, the runner saves that commit to its local backup ref and keeps the checkout until the history reaches the base. The review branch stays unchanged. The fixture temporarily hides the generated Git pointer, checks that a fresh inspection error takes precedence over a previous failure, then restores the pointer and fast-forwards the local base. A matching cleanup generation can now remove the checkout despite the backoff. A new folder at that path prevents restoration. The more specific restore refusal stays visible and the folder contents remain untouched. All heartbeat error descriptions are fixed strings. This sequence exercises local retention and retry decisions only. The reference can publish a remote backup before removing a checkout containing separate history.

[Diagnostic 52294077479](https://github.com/ticoteam/runner-rattle/actions/runs/52294077479) passed registration, conditional backup, restoration and generation-aware removal on 2026-12-28. The [loopback fixture](../tests/worktrees/maintenance.py) also exercises disk reporting. These are hosted shared-syntax results.

On 2026-12-28 around 11:22 UTC, the delivery contributor took on the worktree pass. The initial local implementation was ready around 11:27 UTC. The room-copy and cleanup pass followed by 11:31 UTC. Rattle's standard library supports directory locking and file synchronization. It cannot launch Git directly, so these calls use the shared external process supervisor. No local builds, tests or Git operations on fixtures ran during implementation. Agent usage, cache split and cost were unavailable.

## Preserving local edits

The 2026-12-28 pass around 13:53–13:58 UTC added Linux directory-only nonblocking locks, bounded marker writes and a refusal to remove special files inside ignored output. [The CLI fixture](../tests/worktrees/run.py) places FIFOs at the lock, marker, legacy scratch and ignored cache tag locations. The lock and marker should refuse access, the scratch slot stays untouched, and the cache tag prevents cleanup.

[The conflict fixture](../tests/worktrees/conflicts.py) creates an actual Git merge in a generated linked checkout. It compares the checkout bytes, modes, index stages, HEAD and MERGE_HEAD before and after each removal attempt. It includes partial and complete resolutions, selections from each side, changes to line endings, invalid UTF-8 bytes, conflicting operation markers, a bracketed name with a sibling, and additions and deletions. These are cumulative changes within one merge. The implementation conservatively retains any merge in progress. It does not reconstruct an untouched merge, compare against AUTO_MERGE or move unresolved work aside. Unrelated edits and unknown file names can therefore leave a checkout in place longer than the reference.

[The managed retention case](../tests/worktrees/merge_retained.py) isolates the
input at pinned worktrees.rs 5630. Two untouched conflicts remain open, main
adds `mainonly` and a user edits the task's `other` after the merge stops.
The hub requests removal of this checkout and a clean control together. Only
the control should disappear. A failed removal reports the open operation
while inspection still sees it. The fixture compares both sets of index
stages, stage-zero entries, file bytes and modes, task tip, branch, linked
directory and registration, and the fixture peer's refs. It checks the
logical index entries, allowing Git to refresh its internal stat cache.

By default the edited bytes survive **only in the original checkout**.
The peer still has the old `other`. The pin saves the edit alongside the
task versions of both conflicts, excludes `mainonly` and removes the checkout.

The separate opt-in [merge copy](../src/worktrees/merge_copy.rt) requires
an idle, ordinary managed cleanup, a locally closed task, `synthetic_backup`
and a `merge_draft` object on its local link. The approval names one
task-only `file`, the original task `head` and the `incoming` commit at
`origin/main`. It permits only small flat trees of ordinary non-executable
files with simple ASCII names. The Rattle code checks both heads, rebuilds
the merge, compares the complete staged listing and working file hashes,
and checks again before creating a previously absent local WIP ref. The
supervisor allows scoped Git object commands and passes through the
merge-tree exit status. Status 129 with plausible output must still refuse
the copy (5886). A merge spelled differently can produce different conflict
labels and conservatively refuse the copy.

The new commit has just the task tip as its parent. Only the approved
file's bytes change. The fixture alone transports this ref to a fresh
disposable repository and checks the runner's restore action, including a
non-UTF-8 draft at 6066. A manual resolution, staged resolution, ignored
draft, existing WIP or unsupported Git leaves the original and any existing
ref intact. No path removes the merging checkout, including after a copy.
There is no live transfer, automatic resolution or claim that an external
writer cannot race the checks. Interrupted saves can leave unreachable Git
objects. The report describes a single saved edit and never marks the
whole merge as backed up.

[Hosted storage job 161777668512](https://github.com/ticoteam/runner-rattle/actions/runs/52309923019/job/161777668512) at `96e2dc5` passed the CLI FIFO and merge cases on the shared-syntax diagnostic path. The live-turn and expanded error precedence cases came later.

[Hosted storage job 161783351816](https://github.com/ticoteam/runner-rattle/actions/runs/52311609610/job/161783351816) passed the expanded maintenance and live-turn cases on the diagnostic path.

## Checkout selection and waiting

[The resolver](../src/worktrees/turns.rt) chooses an explicit server lane, then a task-keyed session, then main. Local repository mappings take precedence over a named folder or a shared repository leaf. With synthetic_session_checkouts enabled, a task without a registered worktree gets a separate linked checkout under sessions/bot-ID/TASK in the generated projects directory. Failed creation or verification blocks admission. A memory pass needs its own checkout. Unconfigured synthetic scenarios can still use the generic projects directory. Named folder selection in this pass is local to the turn. It does not update readiness for bots whose folder was learned only from the claim.

The [branch fixture](../tests/worktrees/branches.py) uses one original bot and two branches on the same task. Each branch resolves the original base while keeping its own bot-keyed registration, worktree and draft. A conflicting local repository mapping prevents task checkout. The personal branch turn copies committed content from the original base, omits claim worktree rules and discards the room copy after delivery. These temporary aliases do not modify the persisted runner configuration. A sweep that lacks its own registration mapping still retains those sessions. This pass began around 15:27 UTC on 2026-12-28.

[The polling gate](../src/engine/checkouts.rt) protects overlapping generated checkout paths and a bot's occupied lane while lease processing continues. It leaves the generic projects fallback outside checkout serialization. Once the holder exits, a waiting person takes precedence over a routine. A waiter with a reserved place gives it back after 1.5 seconds, then needs fresh authorization to start. [The loopback fixture](../tests/worktrees/lanes.py) holds one provider open, queues three claimants, stops one waiter and checks start order. It also records the actual provider directory for a renamed bot, a shared checkout and two turns in the same parent task. Alias attempts point to a generated protected folder. No real installation is involved. Shared rebases, upstream task tracking, cross-process scheduling and cold checkout timeout recovery remain open.

For registered checkouts the reuse identity includes the device and inode of both the directory and its Git entry. The runner checks this identity before provider preparation, spawn, start acknowledgement and prompt dispatch. A second fixture replaces a waiting checkout with a new directory at the same path and verifies that the queued turn never starts. Personal copies use their separate room ledger. The checks do not pin directories across system calls.

The identity also includes the selected HEAD, linked worktree registration, common Git directory and configuration file identity and change time. On admission the runner records the commit to which HEAD resolves. After waiting, it reacquires the repository gate and repeats the safety checks, including a fresh commit lookup. The fixture switches the selected branch without changing the checkout directory, introduces a Git index lock during a separate wait, and advances main while the text in HEAD remains unchanged. Each queued turn should leave the writer's work intact and stop before starting. The resolved commit comparison is specific to checkout waiters. Later changes can still occur after the gate is released.

[Repository rules](../src/worktrees/rules.rt) use up to 64 listed relative directories in the session fixture. The runner skips duplicate paths and the reserved repos directory, prefers AGENTS.md to CLAUDE.md, and spends a shared 16 KiB budget on file bytes before whitespace trimming. It does not follow links and will skip FIFOs or multiply linked files. The regular file reader takes one extra byte only for truncation detection. The PI fixture compares delivered headings, text and cut marker, then checks the SHA-256 digest in the session ledger. Personal copies and unconfigured runs do not use this fixture feature. This differs from the reference's support for certain links within a checkout.

If Git fails during automatic task creation, the next turn can retry only an initializing registration whose task, owner, link, saved path, branch, device, inode and base commit still match. The destination must still be absent. A generated branch name conflict forces Git to refuse creation. The fixture then tests an occupied destination and a different base revision before allowing retry. This case covers recovery after a failed Git command. The reference's large cold checkout, elapsed timeout, asynchronous copy queue and removal of partially written files are still gaps.

[Hosted storage job 161788565429](https://github.com/ticoteam/runner-rattle/actions/runs/52313159524/job/161788565429) passed the first lanes fixture, including waiting priorities, cancellation, path selection and alias refusals. Directory replacement during a wait, rule digests and failed initialization retry were added later.

The next diagnostic at `daf20b1` passed queued directory replacement and prompt content checks, then failed the saved digest assertion. The fake PI child had never confirmed the session. It now returns the session ID supplied by the runner, so accepted turns can save the digest. The assertion still compares the independently assembled block.

[Hosted storage job 161793750732](https://github.com/ticoteam/runner-rattle/actions/runs/52314672317/job/161793750732) passed the confirmed PI digest case, queued directory replacement and failed initialization retry. Same-directory branch replacement and late-lock cases came later.

## Task fallback decisions

The [fallback guard](../src/worktrees/fallback.rt) permits an ordinary task to use an explicitly approved local base under projects/bot-ID. It requires synthetic_session_checkouts and matching synthetic_task_fallbacks and repos entries. A non-Git directory must contain a private regular .rattle-unversioned file naming the bot. The admission checks include the directory and marker identities and reread the local approval before startup. A version-zero Git checkout on main can use fallback only with a small set of recognized core and fixture identity settings. A local fixture-upstream with remote set to a dot must resolve to the named branch. A second form is main tracking origin/main with the standard refspec and one fixed, inert relative URL. An existing tracking ref takes the linked checkout path. For a never-fetched origin the Git enumeration must succeed, with no tracking ref, packed refs, alternate common directory, reftable or FETCH_HEAD. A plain leftover task directory may stay in place when the approved Git base has no upstream. Registration, a Git pointer, symlink or worktree administration directory prevents this exception. A memory pass needs its own checkout in every case.

[The fixture](../tests/worktrees/fallback.py) checks actual provider working directories and verifies the failed cases never start or create session trees. It includes a FIFO in the marker slot, a pre-existing unregistered destination, missing and present local tracking refs, a missing configured remote and a successfully isolated memory pass. Dotted or tab-separated section headers, includes, duplicate sections and unknown settings must remain unchanged and prevent fallback. The configuration policy is deliberately narrower than Git's full upstream discovery behavior. It does not contact a remote, reproduce Git stderr or broaden fallback eligibility for unapproved checkouts. This pass began around 15:33 UTC on 2026-12-28.

## Agent rules and prompt reuse

For a generated checkout under projects, [the prompt cache](../src/turn/cache.rt) reads up to 64 KiB of a regular AGENT.md using the bounded file helper at turn start. It uses a digest of those bytes to decide whether to shorten the standing prompt. Every symlink, including a valid local link, receives the full standing prompt. Missing or unreadable rules clear the prior fingerprint after a successful turn. Restored or changed rules require one full turn before shortening resumes. The prompt-only harness with the generic projects directory still supplies an explicit synthetic identity.

[The loopback fixture](../tests/worktrees/guidance.py) observes thirteen fake Claude turns. It records whether each prompt includes the full standing section or its reminder and whether the session was resumed. Targets include a changing local file, a sibling outside that checkout within the disposable root and a dangling link. The test then removes, restores and changes a regular rules file. The hash operation runs in the supervisor outside Rattle proof coverage. This pass began around 15:30 UTC on 2026-12-28.

## Open releases and closed cleanup

The [release handler](../src/worktrees/release.rt) requires an idle runner, an open listed task, release_requested in its detail, a release flag on its remove action and explicit allow_release in the matching local link. It checks the local registration and policies again before moving. A dirty tree, unsaved history, pending file work, another Git operation or an unverifiable path prevents release. No automatic backup runs for an open release request.

A successful release relocates the entire linked checkout to a reserved sibling .left-behind slot, keeping its files, registration and branch. A marker records the original directory identity and commit before relocation. The runner checks those again after moving. If an editor changes the checkout during the move, the runner tries to return it to the original path. A new occupant prevents rollback and both directories remain. A restore can move a verified retained checkout back. The original path reports removed while a released checkout still uses disk space and holds its branch.

For both closed cleanup and open release, a file named .rattle-preserve anywhere in the tree blocks the operation. The [Git guard](../src/worktrees/git.rt) verifies tracked file contents against the stage-zero object IDs. The supervisor checks the marker, linked checkout pointer, backlink and common directory identity before allowing unfiltered Git object calculation or relocation within the registered pair. The fixture handles up to 64 regular tracked files, each up to 1 MiB and up to 8 MiB total. Larger trees and special index modes are kept.

[The fixture](../tests/worktrees/release.py) uses real local Git and a loopback hub. It tests a prior same-size change with restored timestamps and [scheduled edits](../tests/worktrees/interleave.py) immediately before the closed cleanup's object comparison and the open release move. It compares the raw merge index, MERGE_HEAD and files for both text and non-UTF-8 merged paths. The supervisor and Git are outside the checked code boundary. A concurrent same-user writer in the interval between final validation and an ordinary closed cleanup, malicious path replacement and power loss remain unproved. This pass began around 15:14 UTC on 2026-12-28.

## Choosing a saved history

The [local recovery selector](../src/worktrees/recovery.rt) accepts a recovery object on an explicitly approved synthetic link in a disposable projects/repos checkout. Fixture preparation stages the local publication in refs/rattle/published and a saved snapshot in refs/rattle/wip under a task key. The runner compares those commits with the original local task branch. A candidate must include every commit on both required branches. A later snapshot can take precedence when it contains them both. An unrelated snapshot is recorded locally as skipped. The selected head must also contain the single recorded publication or every entry in published_heads, up to eight.

If both generated references are absent the link must name a fresh fallback branch based on main. An existing task branch stays untouched. When the best candidate is ahead of that branch, recovery needs a different locally approved new_branch. A conflicting existing branch prevents the checkout. The runner rechecks the local link and all three sources before recording the selected commit. No source branch is moved during recovery.

[The managed fixture](../tests/worktrees/recovery.py) feeds twelve prepare or restore actions through the loopback heartbeat, then compares the resulting commits, branches, worktree files and original refs. It includes a new fallback, an occupied fallback, diverging histories, a skipped snapshot and a later required publication. The test uses local Git objects supplied before startup. Remote discovery, fetches, in-place fast-forwards, legacy snapshot naming, publishing metadata changes to the hub and power-loss guarantees remain unverified. This pass began around 15:06 UTC on 2026-12-28.

## Preserving an obstructed checkout

The synthetic link must explicitly enable keep_obstruction and a plain folder at the previously removed checkout must contain a regular .rattle-preserve file holding that link ID. The [restore guard](../src/worktrees/kept.rt) checks the current registration, task policy, pending file work, path ownership and Git worktree list. It refuses a checked-out branch, a live Git folder, a generated cache location as the restore target, symlinks, hardlinked files and trees over 4096 entries. A failed check keeps the original path intact. Two limited exceptions let a whole folder move. A node_modules directory inside the folder moves with its contents, subject to the same file checks. A single top-level .git file may name an absent path inside this disposable root. Each component must be plain. Only an explicit missing component qualifies. Links, inaccessible paths, active Git directories and paths outside the sandbox remain disallowed. Closed-task cleanup skips .left-behind including its caches.

With the workspace and repository locks held, the runner reserves a new directory under .left-behind, records its name and the source directory's device and inode, then moves the original tree into a child named files. Earlier reservations remain untouched. The registry records the complete recovery location in restore_source before Git receives an add request. A retry between the move and the final marker write rechecks the recorded directory. A retry after Git fails can use the ordinary initialization path. Only the local marker and command output expose the note. The heartbeat retains the pinned WorktreeStatus shape.

[The fixture](../tests/worktrees/kept.py) interrupts the runner before Git add, models an earlier marker write and requests multiple restores over loopback. It checks directory identities, raw bytes and distinct names after the restart. This implementation uses explicit ownership markers instead of scanning for the newest folder, caps reservations at nine per second and retains the extra files directory. It cannot establish safety against a hostile same-user writer replacing paths between inspection and rename, or prove power-loss durability. This pass began around 15:01 UTC on 2026-12-28.

## Low-space session review

[Session review](../src/worktrees/review.rt) requires synthetic_session_checkouts and an explicit low_disk flag under synthetic_session_review. It runs once in a private generated root, scans up to 4096 session directories under projects/sessions and requests at most 500 keys per page from the loopback hub. Duplicate or unrelated records and failed pages prevent cleanup. Missing records and absent timestamps do not qualify. A worker becoming active during a scan cancels that scan.

The local report lists finished tasks first, then tasks belonging to another bot, then the bot's own tasks. Open tasks need an owner and a full day of inactivity. The fixture supplies a synthetic clock and held lanes. Open tasks appear in the report only. Applying cleanup additionally requires a matching registered task path, branch, owner and locally confirmed closure, unchanged policy in runner.json and all ordinary Git and publication checks. One review considers at most ten closed removals. No task branch is deleted. Automatic free-space sensing in this path, saving dirty sessions and removal of open tasks remain gaps.

[The fixture](../tests/worktrees/review.py) uses 1201 generated session folders, including three linked worktrees. A duplicate on the middle page must prevent all removals. A subsequent complete review checks the 500, 500 and 201 page sizes, ordering across pages, the one-day boundary, held and older records, and preservation of a dirty registered checkout and a symlink. This pass began around 14:21 UTC on 2026-12-28.

## Departed bots

The separate [departure sweep](../src/worktrees/departures.rt) requires synthetic_session_checkouts, synthetic_session_departures.apply and a list of held paths. Only a successful assignment answer can authorize cleanup for up to one minute. A missing or malformed answer prevents removal, as does an assignment whose local repository cannot be identified. Assigned bots and shared repositories are protected by name and Git directory identity. The newest timestamp on a checkout directory, its index and its HEAD log must be at least a day old.

Each pass checks up to twenty candidates in oldest-first order and removes up to ten. A full batch schedules another local discovery without a heartbeat or assignment request. A smaller batch waits an hour before another pass. The scheduler polls between discovery and each individual removal. A scheduled assignment read, invalid answer or event stream outage retires the current authorization. A later successful answer starts over. An in-progress Git operation is synchronous, so a newly arrived event affects the next operation after polling. The runner rechecks the local registration, closed task, repository identity, policy and file publication state. The most recent completed batch is recorded in departures.json.

[The fixture](../tests/worktrees/departures.py) generates twenty linked sessions and injects unknown holds, malformed assignments and a failed assignment read. The only assignment requests during the live case are the failed startup read and its retry. The last eligible checkout is removed alongside checks for repository sharing, recent use, open tasks, pending edits and unpublished commits. The held paths are fixture input. Live OS wake detection, automatic free-space feedback and process enumeration remain outside this test. This pass began around 15:11 UTC on 2026-12-28.

The D59 run exposed stale cached assignments authorizing a second sweep after a cadence change, which removed a returning synthetic bot's checkout. The [interleaving fixture](../tests/worktrees/local_departures.py) holds a generated Git reply to deliver an assignment event during cleanup, injects one failed read, returns a bot, then expires and resumes the loopback stream. Its final two batches remove ten and one checkouts on the same assignment answer. [Hosted D64 storage job 161878663811](https://github.com/ticoteam/runner-rattle/actions/runs/52339439363/job/161878663811) passed this scenario with exact assignment counts, no session queries and retention of a staged draft, later working copy and unpublished commit. That successful path now handles all fixture departures. The opt-in archive feature below preserves additional local versions while keeping dirty worktrees in place.

### Low-space budget

The [space fixture](../tests/worktrees/space.py) sets a synthetic low_space.target_payload_bytes goal for the local batch path. The runner restricts the pass to eligible clean, closed linked sessions. It sums unique regular tracked files on the fixture volume using 512 bytes per allocated block. Only a confirmed removal with no remaining checkout or administrative directory and an unchanged local branch counts. An unverified outcome stops the pass. A previous budget report also prevents replay on restart. A new isolated state directory is needed for a new budget.

The reported estimate excludes Git records, directories and other filesystem effects. The fixture separately samples available filesystem bytes with os.statvfs around each Git removal and logs their signed changes. Concurrent disk activity can make this observation differ from the estimate. Neither value drives real disk management. The fixture checks that the third eligible tree survived the stop, all branch tips remain unchanged, and three distinct binary drafts are recoverable from the original commit, index and working tree. It keeps all local changes and unpublished history in place and does not create eviction refs.

[Hosted D65 storage job 161880748829](https://github.com/ticoteam/runner-rattle/actions/runs/52340047520/job/161880748829) passed this test. It recorded 1,048,576 bytes of estimated tracked payload across two linked checkouts and a positive 1,138,688-byte observed change in available space. The 90,112-byte difference cannot be attributed uniquely to Git cleanup on a shared filesystem.

### Local archive of tracked edits

The separate [archive fixture](../tests/worktrees/archives.py) adds synthetic_session_archives and a private rattle-archive marker under Git metadata. The marker binds the runner, bot, repository identity and task heads. The generated task must be a cleanly registered, unheld departure candidate with edits only to tracked regular files. This narrow path accepts up to 16 flat non-executable files and excludes untracked, ignored, linked, disputed and conflicted work. A local Git stash object keeps the original task head, staged tree and working tree. The runner checks all staged and working blob IDs and rechecks the original files before conditionally creating a previously absent ref under refs/rattle/session-wip with a runner, bot and task suffix.

The fixture recovers all three binary versions directly from Git and checks the original branch, checkout and index remain intact, including in refusal cases. Archives count as zero reclaimed bytes. Existing refs are never overwritten. The feature does not apply a stash, remove a dirty checkout, publish a ref or implement the reference's full parking and recovery protocol. Interrupted object creation can leave unreferenced Git objects in the disposable fixture. This path assumes the generated single-writer environment.

The [archive restart fixture](../tests/worktrees/archive_restart.py) stops only its own test process before or after the conditional ref update. A private receipt stores the verified object ID, original head, registration, checkout identity, file count and pending state before that operation. The next eligible sweep can confirm an already successful write or retry the same object once all staged and working contents match. A competing ref, changed file, missing object or invalid receipt leaves the original checkout available for review. The test advances the fixture's idle timestamps between attempts. It exercises one pending archive at a time without any successful clean eviction consuming that state directory's low-space budget.

[Hosted storage job 161826835613](https://github.com/ticoteam/runner-rattle/actions/runs/52324345887/job/161826835613) passed the worktree fixtures through the departure sweep, including both recovery suites. [Job 161827640685](https://github.com/ticoteam/runner-rattle/actions/runs/52324574920/job/161827640685) passed the open release, pre-existing and concurrent edits, rollback, reoccupied path, merged paths and closed cleanup cases. Neither of these runs included the later resolved-commit comparison.

## Session capacity

The [release fixture](../tests/worktrees/release.py) exercises the related preservation boundary for registered open task worktrees. It replaces a recorded parking path with a different directory and then a link, checks that neither is adopted, and restores the initial directory. A scoped process wrapper pauses immediately before and immediately after a real local Git move. The test sends SIGKILL through a pidfd to the matching child of its own supervisor. A fresh command must use the durable parking record to recover the same inode and bytes in either case. This covers an interrupted clean move. It does not recreate a dirty checkout from a backup ref or test a power loss.

The [capacity fixture](../tests/worktrees/capacity.py) creates 30 empty folders and a parked folder before starting a managed task. Only direct sibling directories with a Git entry count toward the 30-session cap. Directory aliases are skipped. An unreadable inventory or more than 4,096 siblings blocks new checkout creation. The synthetic 5 GiB floor and the cap apply to new worktrees. An existing registered checkout can still start at 4 GiB free and at the cap. The fixture uses 27 detached linked worktrees and three runner-created sessions. The free-space readings are injected. No disk was filled.

With synthetic_session_cap.apply enabled, an ordinary task on an idle runner may free one slot at exactly 30 sessions. The runner checks age by directory modification time and tries the oldest eligible registered session first. Both the active and freshly loaded fixture settings must mark the task closed. The ordinary removal guards remain in force, including checks for local edits, commit history, pending file publication, matching registration and active work. A held checkout stays in place. A single removal must be sufficient. A busy runner, invalid inventory or too little free space prevents this sweep.

The same fixture leaves separate staged and unstaged versions of a draft on the oldest registration. Both survive. It then removes the oldest eligible clean sibling, creates the requested checkout and explicitly restores the released branch after freeing a slot. The reference can archive and restore dirty or open sessions. This pass keeps such sessions intact, so a new task can remain blocked longer.

## Session checkout sizes

The [readiness sampler](../src/services/ready/sizes.rt) implements the [session_sizes.rs comparison](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/session_sizes.rs) for generated trees under `projects_dir/sessions`. Opt in with `synthetic_session_sizes`. A background thread counts real, immediate session directories for each valid bot, totals allocated 512-byte blocks on the same device, and counts each multiply linked file once per bot. The heartbeat includes the 200 largest bot totals, ordered by bot name for ties. The measurement timestamp travels with the totals. A missing sessions directory produces an empty report. An unreadable subtree or a traversal exceeding the synthetic 200,000-entry budget preserves the previous report.

The [loopback fixture](../tests/worktrees/session_sizes.py) compares heartbeat totals with independent Python filesystem queries. It includes a sparse file, links within and across bots, malformed names, symlinked directories, a permission change and more than 200 valid bots. A 750 ms test interval replaces the ordinary 30-minute cadence. The ordinary interval, live mount changes and concurrent hostile replacements remain untested. This pass ran from about 13:12 to 13:15 UTC on 2026-12-28.

## Start reservations during checkout

The [checkout wait fixture](../tests/worktrees/checkout_wait.py) holds a literal worktree add for generated repositories at the process boundary. The independent lease worker must make a waiting request after the 1.5 second grace period and renew the claim once the synthetic server clock has advanced past the original 180 second reservation. The wrapper then lets the real Git command run. The hub checks the order of release, renewal, fresh grant, start and completion, including on a retry after a real branch conflict. A stop on the release request must prevent the provider from opening.

The ordinary scheduler blocks on the synchronous command throughout that wait. In the last case the supervisor receives shutdown at the first poll after Git has returned, while the lease worker is still waiting on the release acknowledgement. That case covers prestart cancellation after Git and before the grant. Cancellation during the Git operation, holding the same checkout while a separate provider makes progress, remote publication and the long fallback wait remain outside this fixture. The server advances its reservation clock synthetically. The grace period and renewal cadence use elapsed time.

## Managed personal rooms

The runner records both the directory and Git directory identities after the copy succeeds. It retains a copy of the owner record during placement and compares it again before provider preparation, launch, start and prompt dispatch. Ordinary room disposal and memory settlement also require the same record. The [ownership fixture](../tests/worktrees/copy_owners.py) changes a directory during clone, substitutes a link before clone, and changes each of the folder, Git directory and external owner while waiting for a reservation. A startup sweep should remove only a known previous copy. A substituted link and its target remain for review. The reference unlinks some such links. The check cannot prevent a concurrent write between identity verification and a system call.

The [managed private room fixture](../tests/worktrees/personal.py) exercises a personal Assistant chat and a personal Make page. A fake Claude child commits, reverts, commits again and writes a loose draft in a disposable clone. It sees committed shared files and no origin. The shared repository retains its uncommitted file and original history. A separate bare comparison clone retains only the initial commit. The page verifies an empty workspace except for its ownership marker. Both directories and their external copy records must disappear after settlement.

The supervisor receives synthetic placeholder variables in a minimal test environment. The fake children require those names to be absent and verify the restricted Git configuration. There are no credentials, push attempts, grant refreshes or helper invocation in this test. The host uses an environment allowlist, so this covers the child boundary and leaves the pinned helper rewriting behavior unverified. A stale memory ledger prevents a personal room at the same path from being allocated or discarded.

## Turn-scoped note commits

The [notes fixture](../tests/worktrees/notes.py) exercises local Git on generated task and main checkouts. It requires the explicit synthetic_note_commits and synthetic_session_checkouts options, a configured bot base and a private rattle-notes marker under its Git directory. The marker binds the bot and runner names to the Git directory identity. A linked task needs a matching ready registration. The provider must exit before the runner records notes on a completed controlled turn. A failed or stateless turn leaves its changes untouched.

Only memory and knowledge directories are eligible. The runner checks the configured checkout, branch, Git gate, regular files, size bounds and owner registration. The supervisor restricts argument vectors, the generated configuration and hooks, and the exact message derived from a validated run ID. A path-limited commit includes a Tico-Run trailer. The fixture verifies an unrelated staged deletion, two versions of a code file, uncommitted scratch, a stateless task commit, a link, a Git attribute file and a disputed bot owner. The synthetic scope excludes publications, artifact holds, rebasing, merging other lanes, stamping older commits and upstream recovery. An unsuccessful commit can leave intent-to-add entries for review.

## Reviewing a reapplied task patch

[The release fixture](../tests/worktrees/rebased.py) uses a local cherry-pick onto a newer generated main branch. The one approved task may leave its active path after review. The release parks the entire worktree and can restore the original directory and commit. The fixture keeps extra unpublished work, different whitespace, a mismatched main commit and incomplete or missing approvals in place.

Only an explicit reviewed_rebase pair in the generated link, a finished review from the loopback listing and a current matching main and task head can enter this path. The task must have one non-merge commit based on the registered starting point. Git compares the patches. Because Git's patch comparison can ignore whitespace, the runner also requires every task index entry to be present on a clean main with the same blob, path and mode. This conservative check supports up to 64 ordinary files and may retain an otherwise releasable tree. There is no remote access, history rewrite or closed-task removal under this exemption.

## Loopback task CLI

On 2026-12-28 the [add fixture](../tests/worktrees/remote.py) added access checks, reservation and checkout reporting through a loopback hub. The generated registration supplies synthetic_worktree_cli with one allowed bot, task, repository, link ID, branch and relative path. Only an explicit write grant and a matching response can activate that registration. The runner never executes setup text from the server. The generated local index check is the only setup operation. Internal runner checkouts keep their existing local path.

[CLI progress](../src/worktrees/remote.rt) records initializing, checkout_ready and ready stages while holding the registry and repository gates. Each operation has its own idempotency key. Transport failure, HTTP 429 and server errors permit at most three retries after the initial request. The first delay is one second, doubling each time. The fast_retries fixture scales delays to milliseconds. The fixture omits random jitter. The first server refusal aborts before Git creates a checkout. Failure while recording checkout_ready leaves that phase available for a later add to finish in place.

The CLI returns the structured refusal as JSON and exits 1, retaining server status, detail, wait data and operation ID. The fixture distinguishes a missing route from a structured not-found response. Locally generated wording differs. It uses explicit task IDs, simulated grants and a local commit as checkout target. General short-ID lookup, machine Git, live grants, hub-linked attach and setup, and arbitrary repositories remain outside this integration. Hosted verification is pending.

## Idle open sessions

The [open review fixture](../tests/worktrees/open_idle.py) permits release of one clean generated task directory with low disk mode enabled. This requires a current bot assignment, a matching open owner on the loopback session page, explicit local open status and approval of the exact starting commit in synthetic_session_review.open_heads. The checkout directory, Git index, HEAD log and recorded turn must have been idle for at least a day. Any unknown holds, active main lane, matching task hold, local edits, ignored drafts, pending artifacts, detached branch, unpublished commit or disputed ownership prevent release. The review only runs after complete session pages and while no workers or parked providers hold the checkout.

The runner records an initializing registration and retains the branch. A future task can recreate the directory when both main and the branch still point at the approved commit. The test opens a new provider turn and checks the original tracked contents, branch and ready registration. An interrupted removal that leaves a directory at the registered path blocks automatic reopening for review. The narrow fixture also retains ignored build output and branches that the pinned runner can discard.

The [review race](../tests/worktrees/review_race.py) holds the generated repository gate while session discovery is outstanding. A claim for the same task takes the main lane. The fixture releases the gate before delivering the claim and delays the stale session response until the provider is active. After the turn completes, the new review retains the recently active task, including its inode, and removes only the unrelated idle one. This interleaving exercises scheduler cancellation of an outstanding session lookup. The reference also tests a race while directly waiting on the Git lock.

[D69 storage](https://github.com/ticoteam/runner-rattle/actions/runs/52342589909/job/161889506627) passed the release and reopen case. [D70 storage](https://github.com/ticoteam/runner-rattle/actions/runs/52342899693/job/161890523310) passed the race assertions but logged a broken pipe. The handler retried a response after cancellation. The corrected fixture returns immediately on that cancellation and joins the handlers before checking that no other exceptions escaped. It allows at most one stale response disconnect and one final claim disconnect during shutdown.

## Interrupted worktree initialization

The [initialization fixture](../tests/worktrees/initialization.py) removes an index, simulates a truncated checkout, changes a mode and leaves a branch registered. Admission and cleanup keep those files in place, even after the index lock disappears. An explicitly enabled generated session can clear Git's exact initializing reason after checking the original head, task ownership, base and worktree links, complete index, tracked contents and clean status including ignored files. Only synthetic_repair_initializing enables this write. A user lock or uncertain registration remains in place. A lock FIFO produces a bounded refusal, whereas the reference permits the turn. The repository metadata guard also rejects an index lock on any sibling in the same Git repository. These cases assume cooperating fixture writers.

## Waiting for a task checkout

The [lock fixture](../tests/worktrees/checkout_locks.py) opts private task lanes into synthetic_session_waits. A pending checkout reserves the selected task path for local scheduling. The runner postpones maintenance, provider preparation and admission until it has verified the real checkout. The shared copy permit is needed for new checkouts. A busy repository gate releases that permit on the same poll. The pending worker keeps renewing and releases the server reservation after the usual 1.5 second grace. The scheduler checks shutdown and lease state again after Git returns.

The test takes real advisory locks in the generated directory. It checks resumed placement, shutdown before starting and one interrupted result with a CheckoutTimeout diagnostic even with a fallback configured. The timeout is injected at the supervisor's Git add-worktree dispatch, without setting a filter or starting a slow child. An interrupted add can retain an initializing record for a verified retry. The fixture covers waiting for the gates, with synchronous Git once acquired. A competing writer taking the repository gate between the probe and guarded operation can still cause a normal placement error. Shared, warm, fallback-to-main, cap eviction and branch catch-up configurations keep their original placement paths.

## External branch movement

The [movement fixture](../tests/worktrees/movement.py) advances a registered task branch in the generated base while the linked session is idle. The next synthetic claim can materialize one regular file in a previously absent, explicitly approved directory. A separate case has identical staged deletion status after a local fast-forward and an intentional staged removal. The local removal stays staged. Additional controls preserve equal-length edits, staged content, an occupied directory, a symlink and a mixed addition and deletion.

This partial implementation requires synthetic_branch_catchup, an idle runner, private generated repositories and a rattle-catchup marker binding the runner, bot, Git directory identity, subtree and exact old and new commits. The runner holds the workspace and repository gates. It checks the registration, both reflogs, the original index, the on-disk tracked bytes and the full tree delta. The supervisor restricts the destination, verifies registration and configuration again and requires the new directory to be absent. Missing evidence leaves the checkout untouched. A failed restore prevents this admission. The single-writer restriction matters because an unrelated writer could create a destination between that last check and Git opening it. This fixture does not cover general rebases, simultaneous writers, packed branch refs, multi-file changes or recovery after an interrupted Git write.

## Memory passes

[Hosted storage diagnostic 52329396163](https://github.com/ticoteam/runner-rattle/actions/runs/52329396163/job/161844223760) at f2a4ec4 passed the branch bot and shared private checkout, guidance, approved fallback, memory exit, discard, retained ownership and unchanged Git heads cases. Later ownership checks have their own test revision.

In a private generated test root, a memory pass requires a registered session branch. It runs in a fresh independent clone at the session's committed HEAD with its origin removed. It cannot use an ordinary task fallback, a warm child, afterwatch or automatic file publication. After provider exit the runner checks both checkout and Git directory identities against a separate owner record. It drops the copy and records changed files or commits in the event stream before terminal settlement. A conflicting registration, changed directory, pending upload, preservation marker, nested checkout or Git lock instead leaves the copy for review.

The [memory pass fixture](../tests/worktrees/memory.py) samples the directories and event log as the hub receives completion. It uses a real local commit and loose file on a failed and a successful synthetic Claude turn. A local bare comparison copy, main and the linked session must retain their original heads. Three controls exercise a preservation marker, path substitution and a disputed owner. This fixture does not publish, reapply uncommitted session edits or recover unfinished private clones after a crash. It preserves ambiguous remnants in the disposable root. Independent cloning costs extra storage and the generated process still runs under the test user's identity.

The first hosted guidance run exposed an invalid test marker. Opening identity is present on full and shortened prompts. The test now checks that identity is always visible and a unique standing strategy line is omitted only when the shortened notice is present.

## Make page isolation

D27 routes a Make page task into an empty directory with a generated room ID even for a personal Assistant claim. The existing owner record binds cleanup to the registration, bot, attempt, directory and inode. No bot checkout is cloned. The two workspace environment variables point at the scratch directory. The origin marker records the attempt. The managed page test runs successful and failed fake Pi turns and checks for separate sessions, discarded local reports, no automatic file upload and an untouched main directory. The lifecycle is a development fixture. The child still runs under the synthetic test user's identity and the shared test root is not an OS sandbox. Explicit page publication remains outside this test.

## Relationship turns

D29 assigns each entity lane a state-local `tmp/relationship-runs/<attempt>` directory. The shared parent is mode 0711 and a new leaf is 0700. The runner verifies its private owner record against the leaf device and inode before passing both workspace variables to a fake provider. Startup and completion use those records to avoid removing unregistered or replaced directories. The two-child fixture requires simultaneous north and south claims on one bot, two distinct session IDs, both lanes in the busy list and cleanup of one without damage to the other. Generated fixtures run as one OS user. UID separation, external publication and full provider-specific conversation teardown remain incomplete.

### Waiting for the initial publication

With synthetic session waits and `synthetic_initial_publication`, a cold task can wait on a separate publication permit. The fixture holds that permit past simulated server second 180 and requires renewal while both the copy and repository gates remain available. Once released, a generated bare repository receives the exact main commit by local Git fetch before task checkout. Both repositories require matching registration and filesystem identities. The receiver permits fast forwards only. This tests local transfer and waiting, leaving remote authentication, remote failure recovery and asynchronous renewal during a slow transfer open.

### Personal chats

A synthetic Pi turn with a private checkout gets a fresh session directory
inside its copy. The runner keeps its private plan state separate, holds the
lane through delivery and attempts removal before forgetting the owner.
Pending auxiliary readers may defer removal beyond the lane. The managed
fixture checks consecutive and concurrent rooms, detached HEAD, unreachable
objects, private session storage and a second runner. It uses a fresh
no-local clone without an intermediate chat mirror. Mirror reuse, its
interrupted refresh and large-repository performance remain open.

Synthetic turn fetches now include personal chats. Flight records distinguish
an initial fetch from reuse with background staging. The fixture ends the
freshness window by changing generation. Five-minute expiry is a unit case.

The standing instructions migration recognizes tracked template aliases
whose literal link is AGENT.md. A read-only index probe requires the
synthetic ownership marker and checks link type and target before any
removal. Staged or local edits, untracked links and other targets stop
the migration. Preparation failures attempt to restore removed aliases.
An interruption after writing the destination can still require manual
reconciliation. The regression checks a single local commit and repeat
runs, without publishing anything.

### Main lane notes

The call at execute/tests.rs line 6659 is an ordinary turn on main. With
synthetic note commits, session checkouts, session waits and initial publication
enabled, one clean unpublished note revision can fast-forward a sealed local
bare receiver. The transfer happens before completion. Task edits stay local.
The fixture checks main calls and ordinary turns, a task, failure, a masked
note, unrelated commits, divergence, a held permit and subsequent retry.
Two or more unpublished commits, non-text content or a conflicting receiver
require review. This does not exercise a live voice session, rebase, external
push or remote authentication. The file checks assume a cooperating fixture
writer and cannot prove safety against concurrent changes.

### Carried backup on a fresh disk

D104 adopts the carried backup as the expected previous head only when the
restored tip contains that backup. A separate history must remain untouched.
The fixture clones and fetches locally to represent separate generated disks.
It checks a later backup, removal after landing, restore, and an unrelated
snapshot. A loose edit blocks removal until explicitly committed in this test.
Saving it automatically and moving a task branch remain gaps.

### Local publication and background downloads

[Freshness fixtures](../tests/worktrees/freshness.py) hold a repository gate,
observe publication and hold two local clone commands across heartbeats.
A successful main lane publication counts toward chat reuse only when the
paired local receiver holds that checkout's HEAD. A failed refresh
invalidates earlier freshness. The supervisor permits a background clone
only to an unoccupied generated staging directory. It drains bounded output
and reaps its own Git process group. The runner checks the latest assignment
and destination before placement. An exit or a stop can leave the staging
folder behind. The optional `synthetic_background_fetch` flag applies to
missing checkouts only. Existing checkouts still refresh synchronously.
No external repository or network transport participates.

### Recovering missing bot instructions

With `sync_bots`, a heartbeat can queue [instruction repair](../src/services/fetch/heal.rt)
for a marked `projects/bot-NAME` checkout whose configured local source
matches the marker. Both instruction paths must be absent. An unreadable
entry or symlink does not count as absence. The scheduler waits until
there are no active workers, parked or retiring children or pending
claims. A busy repository gate causes a retry after two seconds.

The runner first tries an in-place fast-forward. When that cannot bring
back the instructions, the runner prepares a fresh clone under the existing
staging checks. Before moving anything it rechecks the old tip, marker,
instructions and task state. The original directory moves intact to a
sibling named with `.set-aside-`. Nothing in it is deleted. The managed
[cases](../tests/worktrees/freshness.py) cover the original inode, commit,
untracked text and ignored binary draft, a source missing its own
instructions, a packed backup ref, a relative task registration, the busy
gate and instructions returning during a held clone.

This path requires an ordinary generated source and a main or master
checkout descended from its recorded revision. It refuses even stale
worktree registrations and does not use a bare receiver or external
remote. The clone is synchronous. The two renames assume cooperating
writers. If placement fails the runner tries to restore the old directory
only while the destination remains absent. A crash between renames can
leave the full original beside a missing destination. The runner does
not merge or automatically delete a recovery copy.

For [the interrupted clone case](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/gittests.rs#L2183),
both clone paths retain open handles to the generated staging directory
and its initially empty repo child. The supervisor checks both identities
and emptiness of the target before starting Git. Placement and recursive
cleanup require both device and inode pairs to match before and after a
clean Git status including ignored files. A clone with a commit must still
match its source HEAD. A changed tip stays in staging even with a clean
working tree. An unsuccessful clone permits
only empty-directory removal. Cleanup removes the parent only when empty.
The fixture delays a real clone receipt, substitutes either directory or fills the
destination, then checks the unrelated files. It also exercises a clean
replacement, loose and committed drafts inside the original clone and an injected failed exit
after Git returned. A separate case starts with a
partial clone on disk. An old directory has no surviving ownership handle,
so the runner skips it and tries a new name. This preserves leftovers for
review and can exhaust the 64 attempts at reserving a stage. These checks
do not detect arbitrary changes inside Git metadata, edits hidden from Git
status, unrelated refs or a writer racing the final path operation.
An empty source gives a generic failure. The [storage diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52393600263/job/162064073958)
passed the eight interruption controls and the paired slow and empty
checkout cases at d1bc0ed. Checked Rattle results remain separate.

### Initial history and removal safety

With `synthetic_history` enabled, a managed turn records its initial
publication decision for a configured main bot checkout. Under the repository
gate it resolves the branch, HEAD and Git's upstream. Only a fixed phase
name goes to the local flight record. No repository address or ref name
leaves the checkout. The [six cases](../tests/worktrees/history.py) use
a generated bare peer and check refs, branch selections, config and a local
commit after the turns. The [9f42e23 storage diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52394713157/job/162067848689)
recorded all six cases passing. The diagnostic provides no proof verdict.

| Checkout | Flight phase | Meaning |
| --- | --- | --- |
| Tracking, including a local commit ahead | history_current | The upstream resolves. The reference skips the initial publication queue here. |
| New branch at the same commit, or tracking ref gone | history_local | No upstream resolved. The branch stays local. |
| Detached or unborn | history_skipped | No checked-out branch with a commit. Normal checkout capture also refuses an unborn turn before provider launch. |
| Repository gate refused | history_unavailable | No history observation. |

The [reference shortcut](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/execute/history.rs#L190)
asks whether a branch tracks an upstream. It does not compare the tips.
This fixture covers the [decision](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/gittests.rs#L4233).
Rattle has no general publication queue or automatic push for the local case.
Git lookup errors can also yield skipped or local. No cleanup action reads
these phases. The task removal guard checks independently for commits
outside the base checkout's history and retains the task branch even when
its clean worktree can be removed.

### Interrupted session creation

[The managed timeout control](../tests/worktrees/interrupted_add.py) gives the first real Git add a two-second deadline in its test wrapper only. A generated filter observes the locked Git registration, reciprocal pointer and requested branch while checkout is still writing. The normal process supervisor stops that Git process group. Git handles removal of its own unfinished worktree on TERM. A sibling locked worktree with an edit must survive.

Only fresh branches at the exact generated bot session path receive a unique synthetic reflog identity. While the workspace and repository locks are held, the runner checks that the destination and registration are absent, the branch is unused, and the single creation record and loose ref match the attempted commit. The supervisor permits one matching conditional deletion after that timed-out command, without dereferencing a symbolic ref. Pre-existing branches never receive this permission. An empty failed initialization can retry on its existing unpublished commit if that branch still matches. A moved branch stays for review.

The supervisor timeout, Git's signal cleanup and filesystem races are outside the proof target. If Git cannot clean up on TERM, a path remains, or the reflog is ambiguous, the runner leaves the uncertain state in place. No forced removal, global pruning or recovery from an arbitrary kill is claimed.

### When the peer refuses an amended commit

The disposable test in `tests/worktrees/refused_history.py` gives only the fixture permission to push to a temporary bare Git peer. A real non-fast-forward refusal leaves the published branch unchanged. The runner backs up the exact amended commit to its local WIP ref and refuses removal. The fixture carries that ref to the peer. One new disk receives both histories and must report the skipped divergent copy. Another receives only published main and WIP, and restores the copy on a new rescue branch against the main floor.

This is partial coverage of gittests.rs 5853 and 5968. The runner neither pushes nor removes the original checkout automatically. A conflicting WIP ref represents failed storage. The test checks the original commit, loose draft and every ignored file byte for byte. A separate closed local checkout has only ignored files, then a clean control after the fixture moves those files aside. The last inspection repeats after setup checks because Git itself can discard ignored files. There remains a race with a writer outside the workspace lock after that inspection.

### Refreshing a locally edited checkout

The generated idle refresh can opt in with `synthetic_dirty_fetch`. It admits up to eight unstaged regular text edits of up to 64 KiB each, with simple names at the checkout root. It excludes instruction files, modified modes, untracked or ignored content, staged changes and hidden index entries. No incoming commit may touch those paths or the attributes file. Compare the original contents on both sides of Git's fast-forward and update the managed marker only on agreement. The supervisor also disables autostash and overwriting ignored paths for this Git operation.

The ordinary clean-only path remains in use at turn start and when staging for a future chat. Divergent note commits are still withheld. Conflict warnings omit filenames. A change after the final check by a non-cooperating writer remains possible. The fixture checks the working file, index, branch and marker on refusal and includes a clean-only control.

### Main lane additions at a divergent receiver

The opt-in `synthetic_note_merge` path requires the existing sealed publication pair and an otherwise clean checkout. It addresses the main lane part of gittests.rs 2043. The two local Git repositories must each have exactly one new commit with the same parent. Only disjoint complete lines appended to a regular memory/learnings.md may differ. Rattle compares sibling tree entries, checks both additions and the combined text against the turn masks, then constructs the combined tree and checks its ID before advancing the local branch. The local addition precedes the receiver addition. Both parents remain reachable. A retry can recognize the same two-parent merge and publish it without joining the lines again.

The supervisor supplies capped object reads, Git object writes via temporary input files, local fetches and a fast-forward under the existing fixture seals. There is no added merge driver, hook or repository setting. The fixture in tests/worktrees/call_memory.py also changes a line on the receiving side and checks that both histories survive. Other divergent content, overlapping additions, task branch rebases and checkout repair after an interrupted fast-forward remain outside this path. The guards rely on cooperation with the workspace locks. The new cases await hosted verification.

### Task push counts

For gittests.rs 2934 the managed worker records its claim time and requires a provider allocation. At completion the last successful desired answer controls `run_pushes`. For fixtures without update polling, the runner uses the configured or heartbeat features. When enabled it combines claim links with a fresh listing scoped to the bot and task. The listing wait is asynchronous and capped at three seconds. A failed listing still permits claimed paths. A ready registration, linked checkout and matching current branch are required. Only exact push records on the origin branch or a same-name upstream count. The runner omits empty results and journals the completion before delivery.

The tests/worktrees/push_credits.py cases use real fixture pushes to a disposable bare peer, a separate clone, a sibling worktree, changed desired answers, duplicate paths and a lost completion receipt. A unit test covers the inclusive start and a future cutoff. Counts are capped at 1,000 per path with up to 128 distinct paths. This implementation reads Git's files backend with a 1 MiB limit per reflog. Other backends, older logs beyond that limit and unregistered checkouts are unsupported. Like the reference, the second-resolution branch log cannot identify a different writer pushing the same branch during the same second.

### Open task after a move

In the pinned gittests.rs helper at 5671, the listing still says open.
The destination is a string inside the serialized detail_json object.
Managed maintenance now decodes that object and distinguishes the named
destination from this runner. A fresh listing, explicit remove request,
matching synthetic_worktree_links entry including the destination, and
a second read of that approval are required before removing a clean
moved checkout. Pressure retries still require their separate closed-task
authorization. Disk classification accepts the string when the snapshot
identifies the current runner. Legacy boolean disk fixtures remain supported.

The managed test in tests/worktrees/moved.py uses generated Git
worktrees and a loopback hub. It checks clean removal, refusal without local
approval, an ordinary open task, a move naming the same runner, committed
WIP storage and a conflicting backup. A closed local task has only an
ignored file. The runner never pushes these branches to an external
repository. The WIP ref holds committed history only. Local drafts, including
ignored content, prevent removal even after a successful backup. This
preserves the original checkout in cases where the pin saves and removes it.

The [28ceb1f storage diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52387324167/job/162042771090)
passed both the moved-task cases and all eight push attribution cases.

### Divergence on an owned checkout

The follow-up to [gittests.rs 2130](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/gittests.rs#L2130)
uses the previous local sync marker as a common ancestor. After a failed
turn refresh, it compares up to 32 linear commits per side and removes
their shared prefix. A turn-specific prompt names the bot checkout and
the two remaining counts. It can identify a conflicting AGENT.md by
comparing the three blob IDs. It omits commit text and machine paths.
The managed fixture in tests/worktrees/freshness.py checks a one-versus-two
divergence, a shared turn without the owner counts, untouched branch tips and
an unchanged checkout. The d1bc0ed diagnostic passed the original case.

This diagnostic applies to generated main-branch checkouts with a
separate local source. It skips ambiguous ancestry, missing markers,
shallow history and non-main turns. It does not merge, rebase, instruct
the agent to push, or diagnose arbitrary conflicting files. A writer
outside the checkout gates can still change the tips after inspection.

For [shared checkout conflicts](https://github.com/ticoteam/tico/blob/c4cf6bd11319fd042c6d2156ad8bdc991ba35327/runner-rs/src/gittests.rs#L1994),
a new shared turn on an explicitly configured bot checkout rechecks the tree
even within the chat freshness interval. The existing shared prompt can
report uncommitted changes and name AGENT.md when both sides changed it
to different contents. This is a three-blob comparison. It makes no claim
about whether a merge could resolve those changes. The fixture also checks
the next clean fast-forward after the writer restores its draft.
The [b5e61e9 storage diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52395124205/job/162069260910)
passed the conflicting instruction and intervening draft cases. Checkouts selected through a
different bot's shared_from field, arbitrary filenames, rebase and publication
after rejection remain outside this diagnostic.
