# Changelog

All notable changes to `openbot-generic-skills` are documented in this file.

The repository tracks component versions directly in source (`bootstrap.py`
`VERSION`, `lib/openbot_skillkit/__init__.py` `__version__` / `SKILLKIT_API`,
and each skill's `scripts/skill.py` `VERSION`) without git tags or GitHub
releases for now.

## [Unreleased]

### Added
- **Shared library (`openbot_skillkit` `1.2.0`, `SKILLKIT_API = 1`)**: stdlib-only,
  cross-platform (Linux, macOS, Windows) modules for shared paths (including
  `openbot_user_data_dirs`, `detect_openbot_config`, `slugify_host`, and
  `detect_server_name` from `openbot-team-server-v2.json` / `openbot-hosts` /
  hostname), directive frontmatter/template/skill-lock helpers (`directives`),
  atomic UTF-8 file I/O, console/JSON output, config and manifest
  management, env/vault key lookup, setup protocol, deterministic decision
  gates, scratch folders, redirect-refusing HTTP/JSON client, read-only SQLite,
  safe per-skill uninstall, and host shared-copy installation.
- **Repository entry point (`bootstrap.py` `1.1.3`)**: skill-contract CLI
  (`describe`, `setup`, `status`, `gate`, `doctor`, `catalog`, `install-guide`,
  `refresh-guide`, `verify`, `uninstall`, `selftest`) and runtime library
  resolution with non-automatic `ASK:` recovery options.
- **Genericness & portability gate (`doctor.py`)**: read-only working-tree scan
  and fixture suite (`tests/doctor.fixtures`) blocking concrete repository URLs,
  emails, absolute host paths, OS-only snippets, secrets, private addresses,
  OpenBot identifiers, and leaked host config values.
- **Pilot & Hindsight skills**:
  - `dokploy-panel-access` (`2.0.0`, `order: 10`)
  - `dokploy-openbot-setup` (`1.0.0`, `order: 15`): provision, deploy,
    register (stdin one-time claim), inspect (`host-status`), rename, and
    delete containerized OpenBot hosts on Dokploy using `openbot_skillkit`
    and `integrations.dokploy` (`resolve_project`, `resolve_environment`,
    `resolve_provider`, `find_compose`, `compose_names`).
  - `hindsight-setup` (`1.0.0`, `order: 20`)
  - `hindsight-memory` (`1.1.0`, `order: 30`)
  - `hindsight-value-check` (`1.0.0`, `order: 40`)
  - `fleet-sync` (`2.1.0`, `order: 50`): register/unregister hosts, apply 3-tier
    composed `AGENTS.md` (`directives/`, `hosts/<host>/directives/`, and
    `hosts/<host>/agents/<slug>/directives/`) and profile `title`/`description`
    from `openbot-fleet`, mirror skill-injected directives via `sync-skills`,
    capture live changes back, and cleanly detach a host from the fleet via `leave`.
- **CI (`.github/workflows/ci.yml`)**: manual `workflow_dispatch` running
  `python bootstrap.py selftest` across `ubuntu-latest`, `windows-latest`, and
  `macos-latest`.

### Changed
- **Skill-injected directives (`openbot_skillkit.directives`, `fleet-sync` `2.1.0`,
  `hindsight-memory` `1.1.0`)**: add separate `fleet-sync sync-skills
  [--agent] [--prune] [--commit] [--dry-run]` command that reads each live
  agent's `.openbot/skills-lock.json` and `<workspace>/.agents/skills/<slug>/directives/*.md`
  templates (strictly whitelisted `{{agent_slug}}`, `{{agent_name}}`,
  `{{agent_id}}`, `{{host}}` placeholders) and mirrors them into
  `hosts/<host>/agents/<slug>/directives/50-skills/<order>-<slug>.md` with
  `managed_by: fleet-sync`, `source_skill`, `source_version`, and `source_hash`
  (flipping removed/disabled skills to `enabled: false` by default unless
  `--prune`, and respecting `locked: true`). Bundle strict English Hindsight
  policy (including the shared `fleet` bank rule) in
  `skills/hindsight-memory/directives/30-hindsight-memory.md` and document
  `sync-skills` + `apply` in `hindsight-setup`.
- **Unified 3-tier `directives/` layout (`fleet-sync` `2.0.0`)**: replace
  `directives/common.d/`, `directives/common.md`, `hosts/<host>/directives.d/`,
  `hosts/<host>/directives.md`, and `hosts/<host>/agents/<slug>/role.md` with
  one uniform optional `directives/` folder at fleet, host, and agent tiers
  (depth-first numeric-prefix traversal with no fallbacks or generated
  `common.md`; YAML frontmatter is optional for plain Markdown, while any
  frontmatter block requires `enabled` and allows optional `reason` and custom
  metadata keys, preserved on `capture`). Separate fleet/host directives from agent directives using
  `<!-- openbot-fleet:agent-directives -->`, create `hosts/<host>/directives/.gitkeep`
  and `directives/00-role.md` on `register`, and guard multi-file agent
  `directives/` in `capture` (removing `--include-common`).
- Add `fleet-sync leave [--keep-live-directives] [--commit] [--yes | --dry-run]`
  for deterministic single-command removal of a host from `openbot-fleet`
  (detaches shared/host fleet directives back to agent directives in live
  `AGENTS.md`, removes `hosts/<host>/`, and clears local `fleet-sync`
  config/state).
- Require explicit opt-in for `fleet-sync` `standalone` mode: `register` always
  initializes new agents as `composed` (wrapping existing live instructions
  under `# Role Specifics: <Name>`) so enabled `directives/` rules propagate
  automatically, and `setup` puts probed host/path values in defaults so
  re-running `setup` without `--host` preserves the configured host slug.
- Standardize `--dry-run` across `bootstrap.py` and all skills (`setup`, `gate`,
  `uninstall`, `hindsight-value-check report`, and capability actions), replacing
  `gate --status` with `gate --dry-run`.
- Require OpenBot local skill tools (`create_skill`, `revise_skill`,
  `install_local_skill`, `uninstall_skill`) and `refresh-guide` flow instead of
  manual file copies into `.agents/skills/` or `.claude/skills/`.
- Add self-discovery sync flow in `AGENTS.md` and `SKILL.md` (`openbot-generic-skills güncelle` /
  `yenilikleri kontrol et`): pull cleanly, run `bootstrap.py`, run `availability`,
  summarize `git log` / `CHANGELOG.md` changes, label `installed_different_source`
  as behind/differs from repo, and proactively ask the owner for confirmation to
  refresh behind installed skills before applying changes.
- Move host-specific `repo_url` and `repo_path` out of repository source into
  `<Shared>/openbot-config/skills/openbot-generic-skills/config.json`.
- Report skill catalog and install-state inventory as Markdown tables, ordered
  with `hindsight-setup` before `hindsight-memory`.

### Fixed
- **Dokploy OpenBot setup fixes (`skills/dokploy-openbot-setup/`, #8, #9, #11)**:
  require explicit `--slug` or `--compose-id` on `rename` instead of targeting
  the new display name, apply the 6-character padding rule consistently in
  `_target_slug()` for short `--name` lookups, and surface helper/claim
  cleanup failures from `container_ops.blank()` as stderr and result warnings
  without masking primary errors.
- **AGENTS.md install order note (#10)**: include `dokploy-openbot-setup` (15)
  in the dependency-order list.
- **Vault lookup (`lib/openbot_skillkit/env.py`, #4, #7)**: resolve OpenBot
  `userData` vault paths across macOS (`~/Library/Application Support/OpenBot`),
  Windows (`%APPDATA%/OpenBot`), and Linux (`$XDG_CONFIG_HOME/OpenBot` or
  `~/.config/OpenBot`) instead of hardcoding `~/.config/OpenBot`, and remove the
  unused `_default_vault_root()` helper.
- **Dokploy selftest (`skills/dokploy-panel-access/scripts/selftest.py`, #5)**:
  isolate `APPDATA` and `XDG_CONFIG_HOME` in `_env()` so host vault settings
  cannot leak into the ambiguous-vault test.
- **Hindsight value-check DB defaults (`skills/hindsight-value-check/`, #6)**:
  resolve the default `openbot_db` from platform `userData` (honoring
  `APPDATA` on Windows and `XDG_CONFIG_HOME` on Linux) when no explicit
  `openbot_db`, `host_record`, `OPENBOT_CONFIG_DIR`, or `OPENBOT_DB` is set.
- **Workspace root detection (`bootstrap.py`, #1)**: ignore `$HOME` and
  ancestor `.agents`/`.claude` directories outside an OpenBot workspace so
  `repo_path` falls back cleanly to `developer/openbot-generic-skills`.
- **HTTP error stream cleanup (`lib/openbot_skillkit/net.py`, #2)**: close
  `HTTPError` response streams before raising `HttpError` to eliminate Python
  3.14 `ResourceWarning`s.
- **CI & docs (#3)**: run `bootstrap.py selftest` in CI so all skills are
  tested automatically, and fix a wording typo in
  `skills/dokploy-panel-access/SKILL.md`.
