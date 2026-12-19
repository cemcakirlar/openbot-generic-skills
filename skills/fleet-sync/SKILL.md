---
name: fleet-sync
order: 50
description: "Sync OpenBot server registration, 3-tier composed AGENTS.md directives (fleet, host, agent), and agent profile fields (name, title, description) with an openbot-fleet repository. Supports register, unregister, apply (Fleet -> Server), capture (Server -> Fleet), leave, verify, and gate."
---

# Fleet sync

Outcome: multiple OpenBot servers and their `<slug>@<host>` agents share one
clean `openbot-fleet` source of truth for `AGENTS.md` (composed uniformly from
three optional `directives/` tiers: `directives/`, `hosts/<host>/directives/`, and
`hosts/<host>/agents/<slug>/directives/`) and profile metadata (`name`, `title`,
`description`).

Runtime-only files (`skills-lock.json`, avatars, models, routines, and credentials) stay on the live host and are never mirrored into `openbot-fleet`.

## Runtime library

The installed skill folder ships `scripts/skill.py`, `scripts/fleet_ops.py`,
`scripts/selftest.py`, and `scripts/skillkit_bootstrap.py`, not `lib/`. At
startup it resolves `openbot_skillkit` from `OPENBOT_SKILLKIT_PATH`, a checkout
`lib/`, or `<Shared>/openbot-skillkit/lib/`. If missing or incompatible, it
prints `ASK:` (or JSON when `--json` is passed) and exits `2`.

Install or update only through OpenBot's local skill tools (`openbot.create_skill`
or `openbot.revise_skill` with workspace-relative `sourcePath`
`developer/openbot-generic-skills/skills/fleet-sync`). Never copy files into
`.agents/skills/` or `.claude/skills/` by hand.

## Commands

Run from this skill folder with `python3 scripts/skill.py <command>` (on Windows
use `python scripts/skill.py <command>`).

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print this skill signature, config contract, and commands as JSON. |
| `setup [options] [--allow-partial-local-scripts] [--dry-run] [--shared-root PATH] [--json]` | action | Configure `fleet_repo_path`, `fleet_repo_url` (auto-detected from `origin` when blank), `host`, `agents_root`, `openbot_config`, and optional `git_email_domain`; verify Local scripts readiness; save config and manifest. |
| `status [--shared-root PATH] [--json]` | query | Read-only check of registration state, fleet agents vs live agents, and drift summary. |
| `gate [--force] [--dry-run] [--shared-root PATH] [--json]` | decision | Deterministic wake decision; last line `{"wakeAgent": bool, "reason": "..."}`. `--dry-run` does not update state. |
| `register [--host SLUG] [--os OS] [--runtime RT] [--dokploy-app NAME] [--force] [--prune] [--pull] [--commit] [--git-name NAME] [--git-email EMAIL] [--trailer LINE] [--dry-run] [--shared-root PATH] [--json]` | action | Register an existing live server under `hosts/<host>/` in `openbot-fleet`, creating `hosts/<host>/directives/.gitkeep` and `hosts/<host>/agents/<slug>/directives/00-role.md` using each agent's exact live `name` (`--force` updates an existing registration; `--prune` removes stale agents). |
| `unregister [--host SLUG] [--yes \| --dry-run] [--commit] [--git-name NAME] [--git-email EMAIL] [--trailer LINE] [--shared-root PATH] [--json]` | action | Remove `hosts/<host>/` from `openbot-fleet` only, leaving live server and local skill config untouched (dry-run unless `--yes`). |
| `apply [--agent SLUG_OR_ID] [--pull] [--dry-run] [--shared-root PATH] [--json]` | action | Unidirectional `Fleet -> Server`: compose `AGENTS.md` from `directives/` tiers and update changed `name`/`title`/`description` (`--dry-run` lists per-agent changes and `agents_md_diff` as a list of lines). |
| `sync-skills [--agent SLUG_OR_ID] [--prune] [--commit] [--git-name NAME] [--git-email EMAIL] [--trailer LINE] [--dry-run] [--shared-root PATH] [--json]` | action | Explicit `Server -> Fleet`: mirror installed skills' `directives/*.md` templates into `hosts/<host>/agents/<slug>/directives/50-skills/` (disabled via `enabled: false` when removed unless `--prune`; respects `locked: true`). |
| `capture [--agent SLUG_OR_ID] [--allow-standalone] [--commit] [--git-name NAME] [--git-email EMAIL] [--trailer LINE] [--dry-run] [--shared-root PATH] [--json]` | action | Explicit `Server -> Fleet`: record live agent directives (when single-file/empty) and `name`/`title`/`description` changes back into `openbot-fleet`. |
| `leave [--host SLUG] [--keep-live-directives] [--commit] [--git-name NAME] [--git-email EMAIL] [--trailer LINE] [--dry-run \| --yes] [--shared-root PATH] [--json]` | action | One-command clean removal from fleet: strip fleet/host directives from live `AGENTS.md` (keeping only each agent's own directives unless `--keep-live-directives`), remove `hosts/<host>/`, and clean `<Shared>/openbot-config/skills/fleet-sync/` (dry-run unless `--yes`). |
| `verify [--shared-root PATH] [--json]` | query | Compare live `AGENTS.md`, `title`/`description`, `shared_instructions`, and settings against `openbot-fleet` (`runtime` is read-only and never drift). Exit `0` clean, `3` drift or unconfigured. |
| `settings-verify [--pull] [--shared-root PATH] [--json]` | query | Compare live OpenBot host settings and `shared_instructions` against `openbot-fleet`. Exit `0` clean, `3` drift. |
| `settings-apply [--mode preseed\|stage\|when-stopped] [--pull] [--assume-stopped] [--dry-run] [--shared-root PATH] [--json]` | action | Apply or stage OS-agnostic OpenBot host settings and `shared_instructions` (`stage` writes SHA-256-manifested `staged-settings/` for next restart; `when-stopped` refuses with exit `2` while OpenBot is running). |
| `settings-apply-staged [--dry-run] [--shared-root PATH] [--json]` | action | Validate all staged settings files before writing; backs up, writes atomically (`0o600`), records applied marker, and archives to `applied/` or `failed/`. |
| `settings-capture [--commit] [--git-name NAME] [--git-email EMAIL] [--trailer LINE] [--dry-run] [--shared-root PATH] [--json]` | action | Explicit `Server -> Fleet`: capture live allowlisted host settings into `hosts/<host>/settings.json` (strips host-local IDs such as `autoApproveOverrides`). |
| `settings-rollback [--backup ID] [--dry-run] [--shared-root PATH] [--json]` | action | Restore a backed-up OpenBot settings snapshot (`latest` by default) atomically under lock. |
| `uninstall [--dry-run \| --yes] [--shared-root PATH] [--json]` | action | Dry run lists this skill's data folder; `--yes` removes only `<Shared>/openbot-config/skills/fleet-sync/`. |
| `selftest` | test | Run offline unit and fake-OpenBot end-to-end tests. |

Exit codes: `0` ok/ready, `1` error/failed check, `2` setup/answer needed,
`3` verification mismatch or drift.

## Setup and config

Config lives at `<Shared>/openbot-config/skills/fleet-sync/config.json` beside
`manifest.json`. Keys:

- `fleet_repo_path`: path to the local `openbot-fleet` checkout (clone directly
  to `developer/openbot-fleet` inside the invoking agent's workspace; probed from
  `developer/openbot-fleet` when unset).
- `fleet_repo_url`: remote URL of `openbot-fleet` (auto-detected from the
  checkout's `origin` remote during `setup` when blank, with any HTTP(S)
  credentials stripped).
- `host`: host slug in `openbot-fleet` (letters, digits, hyphens; `2..31` chars;
  probed deterministically by `openbot_skillkit.paths.detect_server_name()`
  from `<openbot_config>/openbot-team-server-v2.json` or hostname when unset).
- `agents_root`: OpenBot `Agents` folder on this host (probed from `<Shared>`'s
  parent `Agents/` folder when unset).
- `openbot_config`: OpenBot `userData` directory holding `openbot.db` and
  `automation/` (probed from platform defaults when unset).
- `git_email_domain`: optional DNS domain used to derive the calling agent's
  commit email (`<agent-slug>@<host>.<git_email_domain>`, or
  `<agent-slug>@<host>` when blank).

### Prerequisites checked during `setup`

`setup` verifies that OpenBot's **Local scripts** API (`<openbot_config>/automation/`)
is active and reachable on loopback, and checks `openbot.db` (`projection_agents`)
to ensure every agent on the host exposes Local scripts so `apply` can update
`name`, `title`, and `description`. Do not read `openbot-team-server-v2.json` or
query `openbot.db` directly during onboarding—`setup --dry-run --json` reports
the detected host, agent count, and readiness safely. If the listener is unreachable
or any agent has Local scripts disabled, `setup` prints `ASK:` and exits `2` (pass
`--allow-partial-local-scripts` only if you intentionally want `AGENTS.md`-only
sync for those agents).

## Direction & safety rules

- **Local host only (self-register):** Each host is solely responsible for
  registering and syncing itself. `register`, `apply`, `sync-skills`, `capture`,
  `leave`, and `verify` operate strictly on the calling host. **Never** bundle,
  tar, base64-encode, copy, inject, or execute `fleet-sync`, `openbot_skillkit`,
  or `openbot-fleet` inside another host or container (for example over Dokploy
  file/schedule endpoints, Docker exec, or SSH). If asked to register or sync a
  different host, stop immediately and tell the owner to run `fleet-sync` from
  that target host itself.
- **Stop and report on errors or drift:** On any non-zero exit code (`1` error,
  `2` `ASK:`, or `3` unexpected drift after `apply`), dirty/non-fast-forward
  git state, or pre-flight failure in `apply`, `sync-skills`, `register`, or
  `verify`, stop immediately and report the concrete exit code, error, or
  `ASK:` line to the owner. Never retry blindly, discard local changes, or edit
  fleet/skill repository files or live `AGENTS.md` by hand to force a pass.
- **Initial onboarding is `setup` -> `register` -> `apply` -> `verify`:**
  `register` always initializes every agent on the host in `composed` mode
  using the exact live `name` field (no splitting or guessing; wrapping
  pre-existing instructions under `# Role Specifics: <Name>` in
  `hosts/<host>/agents/<slug>/directives/00-role.md` when needed), never
  `standalone`. If `hosts/<host>/host.json` already exists as a partial entry,
  run `register --force` after previewing with `--force --dry-run`. Always run
  `apply` right after `register` (and check `verify`) so active directives under
  `directives/` and `hosts/<host>/directives/` propagate automatically to every
  agent on initial setup. Only change `profile.json`'s `agents_md_mode` to
  `"standalone"` later when intentionally opting an individual agent out of
  fleet/host directives.
- **Deterministic commit identity (no global git config, no amend hunting):**
  All `--commit` commands derive the calling agent's `user.name` (`<Name>`) and
  `user.email` (`<slug>@<host>.<git_email_domain>` when `git_email_domain` is
  configured, else `<slug>@<host>`) directly from the calling workspace and pass
  them per commit (override with `--git-name` / `--git-email`; add optional
  trailers such as `Co-authored-by: ...` with repeatable `--trailer`). Do not
  inspect old commit history to guess identity or run `git commit --amend`.
- **Normal sync is strictly `Fleet -> Server` (`apply`):** Every tier's
  `directives/` folder (`directives/`, `hosts/<host>/directives/`, and
  `hosts/<host>/agents/<slug>/directives/`) is optional, may be empty, and
  traverses subfolders and `.md` fragments recursively in alphabetical order
  (soft convention: zero-padded two-digit prefixes like `10-`, `20-`, ...; skipping `.`/`_`/`-` files). YAML frontmatter is optional
  (plain Markdown files are enabled by default); when frontmatter is present,
  `enabled` (`true` or `false`) is required, while `reason` and custom metadata
  keys (e.g., `version`, `description`) are optional and stripped from rendered
  `AGENTS.md`. Rendered `AGENTS.md` is capped at 32,000 chars (file fallback also
  respects `CLAUDE.md` when `AGENTS.md` is absent). `name`, `title`, and
  `description` are updated via OpenBot's Local Scripts API
  (`POST /v1/agents/<id>/profile`) when Local scripts is enabled on that agent.
  In `apply --dry-run --json`, `detail.agents_md_diff` is a JSON array of lines
  (`list[str]`), not a single newline-joined string.
- **`sync-skills` is explicit `Server -> Fleet` for skill-owned directives:**
  It reads each live agent's `.openbot/skills-lock.json` and templates from
  `<workspace>/.agents/skills/<slug>/directives/*.md` (substituting only
  `{{agent_slug}}`, `{{agent_name}}`, `{{agent_id}}`, and `{{host}}`), and
  writes `hosts/<host>/agents/<slug>/directives/50-skills/<order>-<slug>.md`
  with `managed_by: fleet-sync`, `source_skill`, `source_version`, and
  `source_hash`. When a skill is removed or disabled on an agent, its managed
  file is flipped to `enabled: false` (audit trail stays visible in
  `render.py --list`) unless `--prune` is passed. Set `locked: true` in a
  managed file's frontmatter to prevent `sync-skills` from overwriting or
  disabling it for that agent. Run `apply` + `verify` after `sync-skills`.
- **`capture` is manual and conservative:** It updates `profile.json` and, when
  changed and single-file/empty, the agent's `directives/` file (`00-role.md` by
  default). When an agent's `directives/` holds multiple fragment files and live
  instructions differ, `capture` refuses and points you to edit those source
  files directly. It never converts an existing `composed` agent to `standalone`
  without `--allow-standalone`.
- **Transition-safe `shared_instructions` & `AGENTS.md`:** `apply` keeps upper fleet/host directives in `AGENTS.md` until `.fleet-shared-instructions-applied.json` confirms the current `shared_instructions` payload has been written via `preseed`, `when-stopped`, or `apply-staged`; once confirmed, `apply` shrinks `AGENTS.md` to agent-only directives with zero gap. `profile.json`'s optional `runtime` (`provider`, `model`, `reasoning_effort`) is read-only (captured by `register`/`capture`, never pushed by `apply`, never treated as drift by `verify`). `gate` wakes agents only for live drift (`AGENTS.md`/`profile`), not restart-only settings drift. `leave` also clears (or stage-clears when running) `openbot-server-shared-instructions-v1.json`.
- **OS-agnostic OpenBot settings only:** `settings/defaults.json` and `hosts/<host>/settings.json` hold only allowlisted OpenBot JSON preference settings (no Docker/`env` variables, credentials, or host-local IDs). `directives/` overrides operate only across enabled files by POSIX relative path (`enabled: false` retains its standard ignored meaning; enabled empty host files clear that slot). `about-user.md` is strict replace-only (host replaces fleet; no merge).
- **`unregister` never deletes live data:** it defaults to dry-run and requires
  `--yes` to remove `hosts/<host>/` inside `openbot-fleet`.

### Removing a host: `leave` vs `unregister` vs `uninstall`

When the owner asks to remove this host from fleet (e.g. `"bu hostu fleetten kaldır"`):
1. Preview with `python3 scripts/skill.py leave --dry-run --json` (or `--yes --commit` when explicitly confirmed).
2. Execute the two external follow-up commands reported in `next`: `git -C <fleet_repo> push origin main` and `openbot.uninstall_skill` (`fleet-sync`).

| Need | Command | Live `AGENTS.md` | `hosts/<host>/` | Local `fleet-sync` config |
| --- | --- | --- | --- | --- |
| Full clean exit from fleet | `leave --yes --commit` | Detached to agent directives only (use `--keep-live-directives` to keep all rules) | Removed + committed | Removed |
| Remove repo entry only | `unregister --yes --commit` | Untouched | Removed + committed | Kept |
| Remove skill config only | `uninstall --yes` | Untouched | Untouched | Removed |
