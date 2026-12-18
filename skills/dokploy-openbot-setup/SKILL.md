---
name: dokploy-openbot-setup
order: 15
description: "Provision and manage OpenBot hosts on a Dokploy panel over its API: create a compose app from a host template, deploy it, register it to the owner's account with a one-time claim, rename it, inspect host status, or delete the app and its volumes. Use when setting up, renaming, checking, or removing a containerized OpenBot host on Dokploy."
---

# Dokploy OpenBot host setup

Outcome: a containerized OpenBot host deployed as a Dokploy compose app,
registered to the owner's account using a one-time claim that stays out of the
repository, panel environment, chat, and logs, showing the requested display
name, and verified with `openbot status`.

Everything runs over the Dokploy panel API with `DOKPLOY_API_KEY` resolved from
the OpenBot vault or environment. No SSH, panel terminal, or browser needed.

## Scope guardrail

The internal `scripts/container_ops.py` schedule/file helpers exist **strictly**
for this skill's own `register`, `host-status`, and `rename` commands. Never
import `container_ops.py` directly or use Dokploy container file/schedule
endpoints to transfer bundles, run ad-hoc shell scripts, or execute another
skill inside a target host container. If a requested operation belongs to that
host's own agent (such as enrolling itself in a fleet), stop and report that it
must be run from the target host itself.

## Runtime library

The installed skill folder ships `scripts/skill.py`, `scripts/container_ops.py`,
`scripts/selftest.py`, and `scripts/skillkit_bootstrap.py`, not `lib/`. At
startup it resolves `openbot_skillkit` from `OPENBOT_SKILLKIT_PATH`, a checkout
`lib/`, or `<Shared>/openbot-skillkit/lib/`. If missing or incompatible, it
prints `ASK:` (or JSON when `--json` is passed) and exits `2`.

Install or update only through OpenBot's local skill tools (`openbot.create_skill`
or `openbot.revise_skill` with workspace-relative sourcePath
`developer/openbot-generic-skills/skills/dokploy-openbot-setup`). Never copy
files into `.agents/skills/` or `.claude/skills/` by hand.

## Commands

Run from this skill folder with `python3 scripts/skill.py <command>` (on Windows
use `python scripts/skill.py <command>`).

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print skill signature, config contract, and commands as JSON. |
| `setup [options] [--dry-run] [--json]` | action | Validate/save config and manifest; probe `dokploy-panel-access` config and `DOKPLOY_URL` / `DOKPLOY_PANEL`; report key source. |
| `status [--name NAME \| --slug SLUG \| --compose-id ID] [--json]` | query | Read-only check of config, vault key, Dokploy project/environment/provider, and optional target compose/container state. |
| `gate [--force] [--dry-run] [--json]` | decision | Deterministic wake decision; last line `{"wakeAgent": bool, "reason": "..."}`. |
| `render-docker (--slug SLUG \| --name DISPLAY) [--repo-dir PATH \| --output-dir PATH] [--compose-dir-pattern PAT] [--base-image IMAGE] [--force] [--dry-run] [--json]` | action | Render `templates/docker/{docker-compose.yml,Dockerfile}` into `<repo>/<compose_dir_pattern>` (default `docker/{slug}`) with host-derived names (`openbot-<slug>`, `-net`, `-data`) and emit `compose_path`. |
| `create --name DISPLAY [--compose-path PATH] [--no-deploy] [...] [--dry-run] [--json]` | action | Create a Dokploy compose app from the template repo (`--compose-path` defaults deterministically from `compose_dir_pattern`), reconcile git fields, and deploy (unless `--no-deploy`). |
| `register [--name DISPLAY \| --slug SLUG \| --compose-id ID] --claim-stdin [--dry-run] [--json]` | action | Spend a one-time claim from stdin inside the running container and apply display name. |
| `host-status [--name NAME \| --slug SLUG \| --compose-id ID] [--json]` | query | Run `openbot status` inside the host container and print the result. |
| `rename --name DISPLAY (--slug SLUG \| --compose-id ID) [--dry-run] [--json]` | action | Change the account display name (`openbot name`) without redeploying. |
| `delete [--name NAME \| --slug SLUG \| --compose-id ID] [--delete-volumes] [--dry-run] [--json]` | action | Remove the Dokploy compose app (and volumes when `--delete-volumes` is passed) and verify removal. |
| `verify [--name NAME \| --slug SLUG \| --compose-id ID] [--json]` | query | Re-read panel connectivity (and target compose/container state when given). Exit `0` verified, `3` mismatch. |
| `uninstall [--dry-run \| --yes] [--shared-root PATH] [--json]` | action | Dry run lists this skill's data folder; `--yes` removes only `<Shared>/openbot-config/skills/dokploy-openbot-setup/`. |
| `selftest` | test | Run offline unit and fake-panel end-to-end tests. |

Exit codes: `0` ok/ready, `1` error/failed check, `2` setup/answer/key needed,
`3` verification mismatch.

## Setup and config

Config lives at `<Shared>/openbot-config/skills/dokploy-openbot-setup/config.json`
beside `manifest.json`. Keys:

- `panel_url`: Dokploy panel `http(s)` URL (probed from `DOKPLOY_URL`,
  `DOKPLOY_PANEL`, or existing `dokploy-panel-access` config when unset).
- `api_key_env`: env/vault key name (default `DOKPLOY_API_KEY`). Value is never
  written to config or printed.
- `project`: Dokploy project name or id holding host apps.
- `environment`: optional environment inside the project (empty uses default).
- `provider`: optional GitHub provider name or id (empty uses the sole provider).
- `service_name`: compose service name (default `openbot`).
- `container_work_dir`: absolute path of the container's persistent volume /
  work directory (for example, the container's `VOLUME`/`WORKDIR`), used only
  for short-lived helper files that are deleted right after each command.
- `template_owner`, `template_repository`, `branch`, `compose_type`: GitHub
  repository holding the host's compose file.
- `template_repo_path`: optional local checkout path of the template
  repository used by `render-docker` when `--repo-dir` / `--output-dir` is omitted.
- `compose_dir_pattern`: relative POSIX per-host directory pattern containing
  `{slug}` (default `docker/{slug}`). Both `render-docker` and `create` derive
  paths deterministically from this pattern so agents never invent a folder layout.

A single host's `compose_path` is intentionally **never** stored in config; only
the `{slug}` pattern is stored so two hosts never share one compose file by
accident (`--compose-path` still overrides it for one-off cases).

## Host lifecycle

0. **Optional Docker template render (`render-docker`):** When provisioning a
   new Docker host that does not already have compose files, run `render-docker`
   with `--slug` or `--name`. It resolves `<repo>/<compose_dir_pattern>`
   (default `<repo>/docker/<slug>`), emits the exact `compose_path`
   (`./docker/<slug>/docker-compose.yml`) to pass to `create`, and derives
   names deterministically from `<slug>`: `project`/`container`/`hostname` =
   `openbot-<slug>`, `image` = `openbot-<slug>:latest`, `network` =
   `openbot-<slug>-net`, and `volume` = `openbot-<slug>-data`. Existing files
   are never overwritten without `--force`.
1. **Create and deploy (`create`):** Validates display name (`6..32` chars when
   folded to slug; short names are padded to 6 chars, names over 32 chars are
   refused), creates the compose app (`appName: openbot-<slug>`), reconciles git
   fields with `compose.update`, deploys, and waits for `composeStatus: done`.
   Use `--dry-run` to preview without calling the panel.
2. **Mint a claim:** Call `openbot.create_server_install_command` with the slug
   (not spaced display text). The owner approves the card. Never save the claim
   to disk or pass it in environment variables or panel settings.
3. **Register (`register`):** Pipe the claim on stdin (`--claim-stdin`). The
   skill writes the claim to a temporary file in `container_work_dir`, runs
   `openbot login --claim --name <slug>` inside the container, deletes the
   helper/claim/output files immediately in a `finally` block, and applies the
   display name with `openbot name` when it differs from the slug.
4. **Verify (`host-status` / `verify`):** Confirm `openbot status` shows the
   server online and signed in. Note that a fresh host has no model provider
   configured until the owner connects one.
5. **Rename (`rename`) / Delete (`delete`):** `rename` updates `openbot name`
   without redeploying; `delete --delete-volumes` removes the compose app,
   containers, and data volume, then polls until `compose.one` returns 404 and
   no container remains.

See [references/panel-api.md](references/panel-api.md) for the exact Dokploy
endpoints, schedule execution details, and failure paths.
