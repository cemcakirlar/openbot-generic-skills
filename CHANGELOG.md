# Changelog

All notable changes to `openbot-generic-skills` are documented in this file.

The repository tracks component versions directly in source (`bootstrap.py`
`VERSION`, `lib/openbot_skillkit/__init__.py` `__version__` / `SKILLKIT_API`,
and each skill's `scripts/skill.py` `VERSION`) without git tags or GitHub
releases for now.

## [Unreleased]

### Added
- **`dokploy-openbot-setup` `1.3.0` (read-only boot `apply_staged.py` runner)**:
  added standalone stdlib `templates/docker/apply_staged.py` (included in
  `render-docker`), explicitly installed `python3` in the Dockerfile template,
  baked `apply_staged.py` into the read-only image layer (`root:root`,
  never executing code from agent-writable shared volumes), and invoked it
  fail-safe before `exec` with explicit `--stage-dir` and `--openbot-config`
  paths (plus parity test against `openbot_settings.ALLOWED_FILE_VERSIONS`).
- **`fleet-sync` `2.4.0` (OS-agnostic settings & `shared_instructions` integration)**:
  added `settings-verify`, `settings-apply` (`preseed`/`stage`/`when-stopped`),
  `settings-apply-staged`, `settings-capture` (strips `autoApproveOverrides`),
  and `settings-rollback`; wired `directives.compose_layered_directives`
  overrides; added transition-safe `apply` (shrinks `AGENTS.md` only after the
  applied `shared_instructions` marker matches); captured read-only `runtime`
  (`provider`, `model`, `reasoning_effort`, excluding `providerAccountId`) on
  `register`/`capture` without treating it as drift on `verify`; updated
  `leave` to clear (or stage-clear) `openbot-server-shared-instructions-v1.json`;
  and prevented `gate` from waking agents for restart-only settings drift.
- **OS-agnostic OpenBot settings & layered directives (`openbot_skillkit` `1.8.0`)**:
  added `directives.compose_layered_directives` (`enabled: false` ignored as
  before; only enabled files participate in POSIX relative-path overrides, empty
  enabled host files clear slots, casefold collision checks, CRLF normalization,
  and UTF-16 code-unit length helper) and
  `openbot_skillkit.integrations.openbot_settings` (allowlisted `settings.json`
  validation, `null`-aware deep-merge, replace-only `about-user.md`,
  `shared_instructions` UTF-16 `<= 8,000` guard and XML-tag check, approval
  `v3`/`v2`/`v1` migration preserving `autoApproveOverrides`, capture stripping
  host-local IDs, `private=True` `0o600` atomic writes, backups/rollback,
  SHA-256-manifested `stage`/`apply-staged` with `applied/` and `failed/`
  archiving, cross-process lock, and conservative liveness detection).
- **Command audit log (`openbot_skillkit.audit`, `bootstrap.py audit`)**:
  append-only, secret-redacted, rotating JSONL audit trail at
  `<Shared>/openbot-config/logs/audit.jsonl` (`0o600` via `fchmod`, 5 MB × 3
  files total, POSIX `flock`, symlink guards, fail-open, `OPENBOT_AUDIT_LOG=0`
  opt-out) wired into `bootstrap.py` and all 7 skills via
  `audit.run_audited(...)` with `required_modules=("audit",)` in
  `skillkit_bootstrap.py`. Queryable with `bootstrap.py audit [--skill]
  [--entry-command] [--since] [--limit] [--failed-only] [--json]`.
  `audit.set_meta(args, values)` attaches recursively sanitized non-secret
  structured metadata (`meta`) to `audit.jsonl` records without weakening
  CLI `argv` redaction (such as `--header`).
  Affected skill patch versions bumped (`dokploy-panel-access` `2.0.1`,
  `dokploy-openbot-setup` `1.2.1`, `hindsight-setup` `1.0.1`,
  `hindsight-memory` `1.1.2`, `hindsight-value-check` `1.0.1`,
  `fleet-sync` `2.3.1`, `comfyui-server-access` `1.0.1`).
- **Shared library (`openbot_skillkit` `1.7.0`, `SKILLKIT_API = 1`)**: stdlib-only,
  cross-platform (Linux, macOS, Windows) modules for shared paths (including
  `openbot_user_data_dirs`, `detect_openbot_config`, `slugify_host`, `slugify`,
  `default_os_name`, `detect_runtime`, `probe_openbot_config`,
  `probe_agents_root`, and `detect_server_name` from
  `openbot-team-server-v2.json` / hostname), directive
  frontmatter/template/skill-lock helpers (`directives`), secret detection and
  redaction (`security`), safe Git operations (`git_ops`), OpenBot loopback
  Local Scripts API and read-only `projection_agents` helpers
  (`integrations.openbot`), Dokploy `api_from_config` (`integrations.dokploy`),
  atomic UTF-8 file I/O, console/JSON output (including `add_shared_args` and
  `emit_shared_root_ask`), config and manifest management, env/vault key lookup,
  setup protocol, deterministic decision gates, scratch folders,
  redirect-refusing HTTP/JSON client, read-only SQLite, safe per-skill
  uninstall, and host shared-copy installation.
- **Contributor guide (`CONTRIBUTING.md`)**: documents shared-library-first
  rules, `skillkit_bootstrap.py` parity, the common skill contract, optional
  skill-injected `directives/` rules, portability/security checks, and test
  commands (linked from `README.md` and `AGENTS.md`).
- **Repository entry point (`bootstrap.py` `1.2.1`)**: skill-contract CLI
  (`describe`, `setup`, `status`, `gate`, `doctor`, `audit`, `catalog`,
  `install-guide`, `refresh-guide`, `verify`, `uninstall`, `selftest`) and
  runtime library resolution with non-automatic `ASK:` recovery options.
- **Genericness & portability gate (`doctor.py`)**: read-only working-tree scan
  and fixture suite (`tests/doctor.fixtures`) blocking concrete repository URLs,
  emails, absolute host paths, OS-only snippets, secrets, private addresses,
  OpenBot identifiers, and leaked host config values.
- **Pilot & Hindsight skills**:
  - `dokploy-panel-access` (`2.0.1`, `order: 10`)
  - `dokploy-openbot-setup` (`1.2.1`, `order: 15`): provision, deploy,
    render host-derived Docker templates (`render-docker`),
    register (stdin one-time claim), inspect (`host-status`), rename, and
    delete containerized OpenBot hosts on Dokploy using `openbot_skillkit`
    and `integrations.dokploy` (`resolve_project`, `resolve_environment`,
    `resolve_provider`, `find_compose`, `compose_names`).
  - `hindsight-setup` (`1.0.1`, `order: 20`)
  - `hindsight-memory` (`1.1.2`, `order: 30`)
  - `hindsight-value-check` (`1.0.1`, `order: 40`)
  - `fleet-sync` (`2.3.1`, `order: 50`): register/unregister hosts, apply 3-tier
    composed `AGENTS.md` (`directives/`, `hosts/<host>/directives/`, and
    `hosts/<host>/agents/<slug>/directives/`) and profile `name`/`title`/`description`
    from `openbot-fleet`, auto-detect `fleet_repo_url` on `setup`, derive
    deterministic per-agent commit identity (`git_email_domain` + optional
    `--trailer`), mirror skill-injected directives via `sync-skills`,
    capture live changes back, and cleanly detach a host from the fleet via `leave`.
  - `comfyui-server-access` (`1.1.0`, `order: 60`): generic ComfyUI HTTP and
    WebSocket access (`health`, `run`, `queue`, `fetch`, `upload`, `discover`,
    `request`) built on `openbot_skillkit.integrations.comfyui` and `net.open_url`
    (redirect refusal, loopback proxy bypass, Vault-backed `headers_from_keys`,
    atomic downloads, `--dry-run` on all actions, lookup-or-ask config policy,
    opt-in `setup --probe-local`, `setup --verify`, host-shared `out_dir` guard
    blocking `Agents/<id>/` paths, fixed `setup` dry-run/update payload, full
    missing-key Vault reporting with `openbot.request_api_key` guidance, and
    non-secret `audit.set_meta` logging).
  - `openbot-linked-servers` (`1.0.0`, `order: 70`): guidance-only skill for
    confirming target server/agent and exchanging tasks across linked OpenBot
    servers over MCP through one persistent task thread (`bootstrap.py` now
    reads frontmatter `version` when a skill has no `scripts/skill.py`).
- **CI (`.github/workflows/ci.yml`)**: manual `workflow_dispatch` running
  `python bootstrap.py selftest` across `ubuntu-latest`, `windows-latest`, and
  `macos-latest`.

### Fixed
- **Redacted API instructions false drift (`openbot_skillkit` `1.5.1`, Fixes
  #13)**: `_read_agent_instructions` in `integrations.openbot` now falls back to
  the non-symlink workspace `AGENTS.md`/`CLAUDE.md` file when OpenBot's Local
  Scripts API returns secret/email redaction masks such as `[redacted-email]` or
  `[redacted]`, preventing false `AGENTS.md` drift on `fleet-sync verify` and
  avoiding capturing masked text into `openbot-fleet`.

### Changed
- **Shared-lib extraction & bootstrap sync (`openbot_skillkit` `1.3.0`)**:
  extracted generic security, Git, OpenBot API/DB, host-probe/`slugify`,
  `dokploy.api_from_config`, and `console` CLI/ask helpers out of individual
  skills (`fleet-sync`, `dokploy-panel-access`, `dokploy-openbot-setup`,
  `hindsight-setup`, `hindsight-value-check`) with no compatibility shims,
  synced drifted `skills/*/scripts/skillkit_bootstrap.py` copies to one
  identical implementation, and added a SHA-256 drift test plus unit tests in
  `tests/test_skillkit.py`.
- **Plain alphabetical directive traversal & deduplicated Hindsight directive
  (`openbot_skillkit.directives`, `hindsight-memory` `1.1.1`)**: removed strict
  numeric-prefix parsing in favor of plain alphabetical traversal (keeping
  zero-padded prefixes like `10-`, `20-`, `30-` as a soft convention) and
  trimmed `skills/hindsight-memory/directives/30-hindsight-memory.md` to
  Hindsight-specific delta rules only (keeping silent corrections explicit).
- **Review fixes (`openbot_skillkit` `1.3.0`, `fleet-sync` `2.2.0`)**: aligned
  `security.PEM_BEGIN_RE` with `SECRET_PATTERNS`, added `-c core.quotepath=false`
  and `_run_git` in `git_ops`, enforced `agents_root` containment on
  `workspacePath` in `integrations.openbot.resolve_workspace`, fixed
  `listener_active` on `OpenBotError`, added `read_db_agents_from_conn` (reused
  by `hindsight-value-check/scripts/audit.py`), split `load_live_agents`,
  aligned `probe_openbot_config`'s `platform_name` parameter, and moved
  `_payload`/`_invalid` to `console` (`emit_payload`/`emit_invalid`).
- **Remove `openbot-hosts` coupling (`openbot_skillkit` `1.3.1`)**: removed
  automatic `<Shared>/openbot-hosts/hosts/*/host.json` lookups from
  `paths.detect_server_name()` (along with its unused `shared_root` parameter)
  and `hindsight-value-check` (`discover_host_record`; explicit
  `--host-record PATH` remains supported).
- **Bundled Docker templates & `render-docker` (`dokploy-openbot-setup` `1.1.0`)**:
  added `templates/docker/{docker-compose.yml,Dockerfile}` and a deterministic
  `render-docker` command (`--slug` / `--name`, `--output-dir`, `--base-image`,
  `--force`, `--dry-run`) that emits host-derived names (`openbot-<slug>`,
  `openbot-<slug>:latest`, `openbot-<slug>-net`, `openbot-<slug>-data`) without
  coupling to any specific target repository.
- **Stop-and-report guardrail (`fleet-sync/SKILL.md`)**: explicitly stop and
  report non-zero exit codes, dirty/non-fast-forward git state, or pre-flight
  failures instead of retrying blindly or editing files by hand.
- **Unicode compose & container collision checks (`openbot_skillkit` `1.3.2`,
  `dokploy-openbot-setup` `1.1.1`, fixes #12)**: normalized Dokploy compose
  name lookups (`find_compose`, `compose_names`) with `paths.slugify` so
  Turkish/Unicode names like `Kızlar` and `kizlar` collide cleanly; checked
  existing `appName` entries and live containers matching `openbot-<slug>`
  before calling `compose.create`.
- **Deterministic compose path pattern (`dokploy-openbot-setup` `1.2.0`)**:
  added `compose_dir_pattern` (default `docker/{slug}`) and optional
  `template_repo_path` config keys so `render-docker` resolves the destination
  folder and emits `compose_path` (`./docker/<slug>/docker-compose.yml`)
  deterministically without agents guessing paths, and `create` derives
  `--compose-path` from the pattern when omitted.
- **Close cross-host injection loophole (`fleet-sync/SKILL.md`,
  `dokploy-openbot-setup/SKILL.md`)**: explicitly enforce local-host-only
  self-registration for `fleet-sync` and forbid reusing `container_ops.py` or
  Dokploy file/schedule endpoints to inject bundles, ad-hoc scripts, or other
  skills into a target container.
- **Skill-injected directives (`openbot_skillkit.directives`, `fleet-sync` `2.1.0`,
  `hindsight-memory` `1.1.1`)**: add separate `fleet-sync sync-skills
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
  (depth-first alphabetical traversal with no fallbacks or generated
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
