---
name: comfyui-server-access
order: 60
description: "Talk to any ComfyUI server over its HTTP and WebSocket API: check health, submit an API-format workflow graph verbatim, follow progress, inspect history, upload or download media, query nodes and models, manage the queue, and send raw requests."
---

# ComfyUI server access

Outcome: any ComfyUI server configured on this host answers HTTP and WebSocket
calls through one deterministic CLI, and every API-format workflow graph is sent
verbatim with no preset or model opinions.

## Runtime library

The installed skill folder ships `scripts/skill.py`, `scripts/selftest.py`, and
`scripts/skillkit_bootstrap.py`, not `lib/`. At startup it resolves
`openbot_skillkit` from `OPENBOT_SKILLKIT_PATH`, a checkout `lib/`, or
`<Shared>/openbot-skillkit/lib/`. If missing or incompatible, it prints `ASK:`
(or JSON when `--json` is passed) and exits `2`.

Install or update only through OpenBot's local skill tools (`openbot.create_skill`
or `openbot.revise_skill` with workspace-relative `sourcePath`
`developer/openbot-generic-skills/skills/comfyui-server-access`). Never copy
files into `.agents/skills/` or `.claude/skills/` by hand.

## Commands

Run from this skill folder with `python3 scripts/skill.py <command>` (on Windows
use `python scripts/skill.py <command>`).

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print this skill signature, config contract, and commands as JSON. |
| `setup [--url URL] [--name TARGET] [--note TEXT] [--header HEADER=KEY_NAME]... [--default] [--remove-target NAME] [--http-timeout S] [--run-timeout S] [--out-dir DIR] [--probe-local] [--verify] [--dry-run] [--shared-root PATH] [--json]` | action | Configure host-shared targets on this host; asks (`url_needed`, exit `2`) when `--url` and `COMFYUI_URL` are unset unless `--probe-local` is passed. `--verify` probes the target after saving. |
| `status [--all] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | query | Read-only check of config, secret key presence, and live `/system_stats` + `/prompt`. |
| `gate [--force] [--dry-run] [--shared-root PATH] [--json]` | decision | Deterministic wake decision; last line `{"wakeAgent": bool, "reason": "..."}`. `--dry-run` does not update state. |
| `health [--all] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | query | Probe `/system_stats` and `/prompt`; report version, latency, queue depth, RAM, and VRAM. |
| `run <graph.json\|-> [--no-wait] [--out-dir DIR] [--quiet] [--dry-run] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | action | POST the graph verbatim under `prompt`; wait via `/ws` with `/history` fallback; download outputs when `--out-dir` is given. |
| `queue [--interrupt] [--cancel PROMPT_ID]... [--clear] [--free] [--dry-run] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | action | Inspect running and pending items, or apply queue/memory actions. |
| `fetch (--prompt-id ID [--list-only] \| --file SPEC) [--out-dir DIR] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | query | Read `/history/{id}` and list or download outputs via `/view`, or fetch one file spec (`output/sub/file.png`, `temp/file.png`). |
| `upload PATH [--type input\|temp\|output] [--name NAME] [--subfolder SUB] [--overwrite] [--dry-run] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | action | Upload through `/upload/image` and print its node reference (`ref`). |
| `discover [--folder FOLDER \| --embeddings \| --nodes \| --schema NODE_CLASS] [--filter TEXT] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | query | List model folders, model files, embeddings, or registered node classes, or inspect one node class schema. |
| `request METHOD PATH [--body TEXT \| --body-file PATH] [--content-type TYPE] [--dry-run] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | action | Raw HTTP call to any endpoint; exits `1` on HTTP 400+. `--dry-run` previews non-GET calls without sending. |
| `verify [--all] [--target NAME] [--timeout S] [--shared-root PATH] [--json]` | query | Re-read target liveness and config; exit `0` verified, `3` mismatch or unconfigured. |
| `uninstall [--dry-run \| --yes] [--shared-root PATH] [--json]` | action | Dry run lists this skill's data folder; `--yes` removes only `<Shared>/openbot-config/skills/comfyui-server-access/`. |
| `selftest` | test | Run offline end-to-end tests with fake HTTP and WebSocket servers. |

Exit codes: `0` ok/ready, `1` error, `2` setup/answer/secret needed,
`3` verification mismatch.

## Setup and secrets

Config lives at `<Shared>/openbot-config/skills/comfyui-server-access/config.json`
beside `manifest.json`. That file is **host-shared** across every agent on this
host.

### Config discovery policy (lookup -> ask -> save)

1. Read `<Shared>/openbot-config/skills/comfyui-server-access/config.json`
   (and any runtime `COMFYUI_*` override env vars).
2. If the target URL or header key mapping is missing, stop and `ASK:` the owner
   for the approved values, then save them with `setup`.
3. Never guess endpoints, scan ports or hosts, or harvest URLs, headers, or key
   names from other agents' workspaces, other hosts' repositories, chat history,
   or remote machines (such as `openbot.user_computer`).
4. Pass `--probe-local` to `setup` only when the owner explicitly wants to
   probe `http://127.0.0.1:8188`.

### Secrets and Vault keys

`headers_from_keys` maps each HTTP header name to an environment or OpenBot
Vault key name. Values are resolved at call time via
`openbot_skillkit.env.resolve_api_key` and are never written to config, echoed
in output, or forwarded across redirects (redirects are refused on every HTTP
call; loopback bypasses HTTP proxies).

When one or more header keys are missing, `status`, `verify`, `health`, and
capability commands exit `2` and list every missing key in `missing_keys`. Check
saved keys with `openbot.list_api_keys` and request missing keys with
`openbot.request_api_key`. Never ask for secret values in chat or paste them
into `config.json`.

### `out_dir` default and scope

`out_dir` defaults to `""` (empty string), which is valid and recommended on
multi-agent hosts:

- `run`: skips downloading outputs unless `--out-dir` or `COMFYUI_OUT_DIR` is
  passed.
- `fetch`: downloads to the caller's current working directory (`.`) unless
  `--out-dir` or `COMFYUI_OUT_DIR` is passed.

Do not invent or guess an `outputs` directory. `setup --out-dir` rejects any
agent-private path under `Agents/<id>/` (exit `1`) because `config.json` is
shared by all agents on the host. Clear a previously set shared value with
`python3 scripts/skill.py setup --out-dir "" --json`.

Runtime overrides: `COMFYUI_TARGET` selects a target when `--target` is absent,
`COMFYUI_URL` overrides the selected target URL for one call, and
`COMFYUI_HTTP_TIMEOUT`, `COMFYUI_RUN_TIMEOUT`, `COMFYUI_OUT_DIR` override the
matching config defaults.

Audit note: `--header` arguments remain redacted in `argv` in `audit.jsonl`,
while `setup` records non-secret structured metadata (`config_scope`, `changed`,
and `headers_from_keys` key names only) under `meta`.

## Safety and pass-through rules

- `run` expects ComfyUI API format (node id -> object with `class_type` and
  `inputs`) and sends it verbatim under `prompt`.
- Downloaded outputs stay strictly inside `--out-dir`; traversal paths and
  symlinks are refused, and writes are atomic.
- Missing config, ambiguous Shared folder, or missing header key prints `ASK:`
  and exits `2`; never guess a URL or secret.

Endpoint reference: [references/api-endpoints.md](references/api-endpoints.md).
