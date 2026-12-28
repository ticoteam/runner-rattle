# Language compatibility review

The implementation targets [Rattle revision 3237c149](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle), x86-64 Linux, with the Rust dialect selected by the crate root. Plain Rattle modules carry additional scalar contracts. A checked build and its own runtime tests are the authority for compatibility. The source audit below can run independently while the compiler bootstraps.

## Hosted diagnostic

In a trusted GitHub-hosted ubuntu-24.04 job, run `python3 ci/compatibility.py toolchain/rattle` from the application checkout with the pinned toolchain in `toolchain`. Keep the complete library tree, including the symlink targets under library/third_party, and the compiler, examples and dialect tests. The script verifies the toolchain HEAD and writes only project-relative locations, public symbol names and counts. It launches neither compiler nor program. Retain `compatibility/summary.json` and `compatibility/findings.jsonl` with the workflow revision.

* **High** identifies explicit syntax or API hazards and call names with no local declaration or spelling in the indexed library and no usage in the comparison corpus.
* **Review** covers library mentions without visible declarations, associated functions missing from an identified type, derive names and macro calls without examples. Macro generation, imports or trait methods can supply these.
* **No finding** means only that the scan did not identify one of these patterns. Receiver types, overloaded operators, lifetimes, generic bounds, desugaring, ghost requirements, termination and memory behavior remain for the compiler and its proofs. A local function with the same name as an unsupported method can conceal a problem. Uses in the compiler or examples can also require context missing from this crate.

## Source observations

| Area | Evidence at the pin | Engineering decision |
| --- | --- | --- |
| Child process control | The [standard library notes](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/README.md) document process ID and exit support, no process launcher, and no environment mutation. | A separate synthetic supervisor runs local Git and fake provider processes. Its process handling and environment are outside the executable's proof. |
| Linux child ownership | The [process helper](processes.md) uses Python subprocess, Linux prctl, fork and waitpid for private synthetic children. | Rattle drives the fixture protocol and parses the status. All OS signal, pipe, exit and descendant handling is outside Rattle proof coverage. |
| File locks and persistence | The [filesystem control implementation](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/third_party/rust/std/src/fs/control.rt) defines try_lock, set_len, sync_data and sync_all. File construction also uses [OpenOptionsExt](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/third_party/rust/std/src/fs/options.rt). | Reading file.rt alone missed the split impl. The journal uses the standard API. Actual persistence and crash behavior require runtime evidence. |
| Rust dialect | The [dialect guide](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/tests/dialect/README.md) describes module lookup and conditional syntax, different collection traits, lazy method selection, and special forms for strings and slices. | Use name.rt and nested files under name/. Avoid procedural macros. A separate syntax diagnostic during bootstrap checks a limited common subset and has no Rattle verdict. |
| Proof boundary | The [language guide](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/GUIDE.md) distinguishes checked memory safety, contracts, partial and unconfined functions, and the limitations of unproved code. | Keep arithmetic contracts small. The upload deadline and window bounds remain independent of I/O and mutable containers. A scalar postcondition cannot establish that a stream finishes or a journal is durable. |

## First hosted result

The [source audit in graph run 52288307885](https://github.com/ticoteam/runner-rattle/actions/runs/52288307885) reported zero spelling findings across 57 application modules. It indexed 1,049 library sources, 4,920 compiler sources, 169 examples and 212 dialect test sources. Matching call sites included 2,675 library declarations, three library mentions and 4,886 local spellings. Matching a local spelling is particularly weak evidence because unrelated implementations can use the same method name. The checked verdict was null. This run supplies no typecheck, executable, proof or timing evidence for the application.

The source audit began around 11:43 UTC on 2026-12-28 while AnTT was bootstrapping. The handoff to hosted CI was around 11:44 UTC. The same agent handled delivery, worktrees, inventory, cleanup and this review. No additional delegation or local verification occurred.
