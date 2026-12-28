# Synthetic fallback, environment and staged skills

The provider worker traced these paths from 12:08 UTC on 2026-12-28. No operator environment, real credential, vendor CLI, installed skill or account is used. The tests require a disposable root and the trusted GitHub-hosted worker.

[Diagnostic run 52292944085](https://github.com/ticoteam/runner-rattle/actions/runs/52292944085) passed the supervised material checks. Checked Rattle verification remains open.

| Pinned reference and case | Rattle code | Trusted test |
| --- | --- | --- |
| env.rs 1053, 1239, 1313, 1346 | turn/environment.rt derives synthetic hub-tool, repository and non-secret setting labels. The projected labels participate in keeper identity. | tests/providers/environment.py exercises a fake Pi child. Reserved names are a subset, duplicate settings are dropped and actual hub tools and gh are outside this fixture. |
| fallback.rs configured_for, inherited effort, compact_at, named refusal and subscription override | turn.rt | tests/turn/check.py routes and fallback |
| fallback.rs limited_config, choose, next_choice, spent login, mismatched harness, blocked slots | turn.rt | routes passes through Pi, Claude and the gateway, then exhausts slots |
| fallback.rs login, Limits, reset and success | turn/quota.rt | routes checks shared and isolated profile keys, expiry boundary, completion and per-bot Pi |
| env.rs reserved settings, operator values and fixture isolation | turn/environment.rt | tests/turn/check.py material and tests/material/check.py reject reserved names and invalid fixture labels |
| warm.rs blanking, relending and drop | turn/environment.rt and engine/material.rt | tests/material/check.py warm and again check file permissions, blank state between turns and one reused Pi process |
| hosts/claude.rs warm reuse, switching label mode and release, hosts/antigravity.rs unavailable label | engine/worker.rt and turn/environment.rt | tests/material/check.py bare, lend, relend, unlabeled, single, denied and reserved observe the child boundary |
| company_skills.rs canonical, parse_files, verified and wanted | turn/skills.rt | material checks UTF-8 canonical order, path rules, repetition, missing SKILL.md, binary data and aggregate length |
| company_skills.rs read_skills, stage, receipt and cache | engine/material.rt and turn/skills.rt | tests/material/check.py skills, cached, link and none exercise bad hashes, duplicate entries, one valid fetch, receipt key, staging link refusal and absent listing |
| hosts/codex.rs set_skill_roots, Claude add_dirs, Antigravity additionalDirectories, Pi skill | providers/*.rt | tests/providers/replay.py skill_root covers all four and a Codex refusal |

## Fixture contract

Use `company_skills: true` on synthetic claims to fetch `attempts/{aid}/skills` and `skills/bundles/{sha}` from the test hub. The worker verifies bundle hashes over canonical UTF-8 JSON with an existing fixed SHA-256 bridge operation, including on cache hits. It stages only plain text in the temporary state directory. Existing links, unexpected files and changed contents exclude the stage. A missing listing or a 30-second preparation timeout lets the attempt continue without extra skills. Receipts use a digest-derived idempotency key and land before provider startup. Tests never execute the staged contents.

Supply `fixture_environment` with uppercase `TICO_FIXTURE_` keys and short labels containing letters, digits, underscores or dashes. `HUB_BOT` comes from the synthetic claim. `synthetic_lease: true` creates an owner-only lease file carrying a test label derived from the attempt ID. The fake reads its path via `TICO_LEASE_FILE`. Reuse replaces the label and release blanks the file before parking. A failed revocation stops the child. This label confers no access.

A company fallback onto regular Pi needs the availability label `OPENROUTER_API_KEY` in `fixture_keys`. No key value is accepted by this interface. Gateway readiness remains an explicit synthetic flag. Login quota holds use a declared `reset_epoch` or a 30-minute expiry, with optional `isolated_logins` selecting separate per-profile holds. The deterministic `--turn` quota operation accepts a timeline of second-resolution test timestamps.

At 16:18 UTC I moved synthetic label revocation ahead of provider stdin closure. The non-kept Claude fixture reads the empty file when its input closes. Another Claude child serves two turns with separate labels and an empty file between them. Antigravity claims with blocked label paths leave existing entries alone and prevent the child from starting. If atomic publication fails the writer removes only a temporary file it created. The replacement and fallback checks in tests/providers/restart.py and tests/providers/side.py require both children to see a current label and leave an empty file at the end. The labels are inert strings derived from synthetic attempt IDs.

## Remaining gaps

The fixture allowlist omits live vault, authentication, payer and secret-file handling. The local warm lease lacks a privileged owner transition and real relay revocation or grace. Skill staging runs in the single scheduler and has no two-day pruning, UI menu, repair of a damaged cache entry, parallel fetch or race-safe replacement of a changed stage. The harnesses get synthetic path arguments and the approved directory through an absolute fixture environment path. Skill-enabled calls do not park until their skill digest can participate in the parking key. Only the synthetic readiness and selected quota decisions are checked. Actual subscription, capacity retry and provider-specific quota reset handling remain incomplete.
