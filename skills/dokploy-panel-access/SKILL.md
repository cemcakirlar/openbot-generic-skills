---
name: dokploy-panel-access
order: 10
description: "Call the Dokploy panel API with a saved panel address and an API key resolved from the OpenBot vault or environment. Use when the owner asks to inspect or operate a Dokploy panel, to find which panel endpoints and fields are available, or to set up Dokploy API access, without creating database or application resources on its own. Refresh it from its repository checkout when the owner asks for the latest version."
---

# Dokploy panel access

Outcome: a saved Dokploy panel address on this host and a deterministic Python
client that calls panel endpoints with a key resolved from the OpenBot vault or
the command environment. This skill owns panel connection setup, the key
resolution flow, the API endpoint map, and safe removal of its own stored data.
Creating projects, databases, or applications is a separate task and needs the
owner's explicit request.

## Runtime library

The installed skill folder contains `scripts/skill.py` and
`scripts/skillkit_bootstrap.py`, not the repository's `lib/` folder. At startup
the skill resolves `openbot_skillkit` from `OPENBOT_SKILLKIT_PATH`, then a
repository checkout's `lib/`, then the host shared install at
`<Shared>/openbot-skillkit/lib/`. The host install is created or updated from
the `openbot-generic-skills` repository with `python3 bootstrap.py` (see that
repository's `AGENTS.md`).

Install or update this skill itself only through OpenBot's local skill tools:
`openbot.create_skill` or `openbot.revise_skill` with the workspace-relative
folder `developer/openbot-generic-skills/skills/dokploy-panel-access`, then
`openbot.install_local_skill` for other agents. Never copy this folder into
`.agents/skills/` or `.claude/skills/` by hand; manual copies are unmanaged and
show "OpenBot did not install this skill...".

## Refreshing this skill

When the owner says `dokploy skill son sürümü al`, `dokploy skillini güncelle`
or otherwise asks for the latest version of this skill, refresh it from the
`openbot-generic-skills` checkout inside your own workspace without asking for
command details:

1. Locate the checkout at `developer/openbot-generic-skills` (workspace-relative).
   If it is missing, clone it there from the `repo_url` in the host config at
   `<Shared>/openbot-config/skills/openbot-generic-skills/config.json`, or from
   the repository URL the owner gave you. `refresh-guide` prints the configured
   URL and path, or the `python3 bootstrap.py setup --repo-url <url>` command to
   set it when missing.
2. Run `git status --short`; when the checkout is clean run `git pull --ff-only`.
   If there are local changes or the pull cannot fast-forward, stop and report
   what blocks it; never discard uncommitted work or reset the checkout.
3. From the repository root run `python3 bootstrap.py` to update the shared
   `openbot_skillkit` on this host.
4. Run `python3 bootstrap.py refresh-guide dokploy-panel-access --json` and
   follow it: `openbot.list_local_skills`, then if present
   `openbot.read_local_skill` for `skillId` and `version`, then
   `openbot.revise_skill` with `expectedRevision=version` and `sourcePath`
   `developer/openbot-generic-skills/skills/dokploy-panel-access` (or
   `openbot.create_skill` with that `sourcePath` if absent). `revise_skill`
   installs the new revision for this agent only.
5. Use `openbot.install_local_skill` with `agentId`, `skillId` and the new
   `revision` only when the owner also asks to update another agent. Report the
   skill version and new revision; never edit installed copies under
   `.agents/skills/` or `.claude/skills/` by hand.

## Shared library recovery

If the shared library is missing, unreadable, or has an incompatible
`SKILLKIT_API`, the command prints `ASK:` (or a JSON payload when `--json` is
passed) and exits `2` without traceback or automatic repair. The message asks
the owner to choose one numbered recovery option: run `bootstrap.py` from an
existing `openbot-generic-skills` clone with `--shared-root`, clone the repo
first if the folder is missing, or point `OPENBOT_SKILLKIT_PATH` at a valid
copy. JSON output includes `recovery: {"automatic": false, "kind": "...",
"options": [...]}`. `describe` includes a `skillkit` object with the loaded
API, version, source (`override`, `repo`, or `host`) and path.

## Commands

All commands run from this skill folder with `python3 scripts/skill.py <command>`
(on Windows use `python scripts/skill.py <command>`).

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print the skill signature, commands and config contract as JSON. |
| `setup [--url URL] [--api-key-env NAME] [--shared-root PATH] [--dry-run] [--json]` | action | Validate the panel URL and key name, save config and manifest, and report whether the key is actually available. Exit 0 ready, 2 answer or key needed, 1 invalid input. |
| `status [--shared-root PATH] [--json]` | query | Read-only readiness check: config, key resolution, and one live `project.all` request. Exit 0 ready, 2 setup or key needed, 1 auth or panel failure. |
| `gate [--force] [--dry-run] [--shared-root PATH]` | decision | Deterministic routine gate. The last line is JSON `{"wakeAgent": true|false, "reason": "..."}`. Wakes on missing config/key or changed config/key fingerprint; `--dry-run` does not update state; `--force` wakes once. |
| `get ENDPOINT [--param key=value ...] [--shared-root PATH]` | query | Call a read-only endpoint, for example `get project.all`. Prints the JSON response. |
| `post ENDPOINT (--json JSON \| --json-file PATH \| --json -) [--dry-run] [--shared-root PATH]` | action | Call a write endpoint. `--dry-run` prints the method, URL and payload field names without sending or printing values. |
| `verify [--shared-root PATH] [--json]` | query | Re-read the panel with `project.all` to confirm config and key still work after setup or a change. Exit 0 verified, 3 not verified. |
| `uninstall [--dry-run | --yes] [--json]` | action | Dry run by default: list only this skill's data folder. `--yes` removes only `<Shared>/openbot-config/skills/dokploy-panel-access/`. |
| `selftest` | test | Run the offline end-to-end suite with a local fake panel and a temporary shared root. Exit 0 passed, 1 failed. |

Exit codes: 0 success or ready, 1 error or failed check, 2 setup or an answer
is needed, 3 verification mismatch.

## Setup and API key

The config file lives outside the installed skill folder, at
`<Shared>/openbot-config/skills/dokploy-panel-access/config.json`, with
`manifest.json` beside it.

```json
{
  "panel_url": "https://dokploy.example.com",
  "api_key_env": "DOKPLOY_API_KEY"
}
```

- `panel_url` is required and validated as an `http` or `https` address. The
  `DOKPLOY_URL` environment variable overrides it at read time and is never
  written to config.
- `api_key_env` names the key to read; it defaults to `DOKPLOY_API_KEY`. The key
  value itself is never written to config, logs, or output.
- Setup never passes silently just because a key happens to exist. After saving
  config it resolves the key and reports whether it came from the environment or
  the vault. If the key is missing or ambiguous, setup saves the panel address,
  prints `ASK:` and exits 2 until the key is provided.
- Key lookup order: the process environment variable named by `api_key_env`,
  then `OPENBOT_VAULT_DIR` (an agent vault folder), then the single matching
  entry under the OpenBot `userData` vault
  (`~/Library/Application Support/OpenBot/agent-api-keys/.vault/*/` on macOS,
  `%APPDATA%/OpenBot/agent-api-keys/.vault/*/` on Windows,
  `$XDG_CONFIG_HOME/OpenBot/agent-api-keys/.vault/*/` or
  `~/.config/OpenBot/agent-api-keys/.vault/*/` on Linux). If more than one
  vault entry matches, the key is reported as ambiguous and the caller must
  inject it in the environment of the command.
- Never ask for the key in chat prose. Resolve it through `openbot.list_api_keys`
  or `openbot.request_api_key`; when a vault path is returned, pass its contents
  only in the environment of the single command that needs it, or rely on the
  vault lookup above.
- Missing or ambiguous shared root prints `ASK:` and waits for
  `--shared-root <Shared path>` or `OPENBOT_SKILLS_HOME`.

## Calling the panel

```bash
python3 scripts/skill.py get project.all
python3 scripts/skill.py get postgres.one --param postgresId=<id>
python3 scripts/skill.py post project.create --json '{"name": "<project>"}'
python3 scripts/skill.py post project.create --json '{"name": "<project>"}' --dry-run
echo '{"name": "<project>"}' | python3 scripts/skill.py post project.create --json -
```

- Endpoints use `entity.action` names such as `project.all` or
  `project.create`. `get` takes repeatable `--param key=value`; `post` takes a
  JSON object via `--json`, `--json-file`, or stdin.
- Put payloads that carry passwords or connection values on stdin or in an
  untracked file, never on the command line. `--dry-run` shows only payload
  field names so it cannot leak those values either.
- Read-only calls are the default. Any create, update, deploy, or delete call
  needs the owner's explicit request for that action.
- `references/api.md` lists common read and write endpoints, fields and failure
  paths. For exact schemas, read `settings.getOpenApiDocument` from the panel.
- `status` is the live read-only check. A missing key exits 2 before any
  request; an invalid key or panel failure exits 1. On 401/403, stop and replace
  the vault key once; do not loop.

## Decision gate

`gate` is local and fast: it checks that config and key are available and
compares a fingerprint of the panel URL, key name, key source, and vault file
stat data with `<skill_root>/state/gate.json`. It wakes the agent when setup or
the key is missing, when the fingerprint changes, on the first run, or with
`--force`. It never calls the model and does not make a network request; the
agent runs `status` or a capability command after waking. `--dry-run` reports the
decision without writing state.

## Uninstall

`python3 scripts/skill.py uninstall` lists the files in this skill's data folder
without changing anything. Add `--yes` to remove only
`<Shared>/openbot-config/skills/dokploy-panel-access/`. Host-wide data under
`openbot-config/host/`, other skills' folders, the installed skill copy and
OpenBot routines are never touched. The command refuses a symlinked folder or a
folder containing links, and is safe to repeat after removal.

## Cross-platform and tests

`lib/openbot_skillkit` is standard-library Python only and supports Linux,
macOS and Windows: `pathlib` and `tempfile` paths, UTF-8 file I/O, `os.replace`
atomic writes, guarded `chmod`, `sys.executable` subprocesses, ASCII-safe JSON
console output, and `Path.as_uri()` read-only SQLite connections.

`python3 scripts/skill.py selftest` works offline. It creates a temporary shared
root and vault, starts a local fake HTTP server on `127.0.0.1`, uses a fake
`DOKPLOY_TEST_API_KEY`, and removes `DOKPLOY_API_KEY` from the test environment,
so the real host config and vault key are never read or changed. It covers
setup, missing and wrong keys, status, get, post, dry run, verify, gate,
vault lookup and uninstall. It also copies the skill into a temporary
`OpenBot/Agents/.../.agents/skills/` tree to verify host-shared library
resolution, the `ASK:` options when the library is missing or deleted, invalid
overrides, broken imports, incompatible library API versions, and that no
automatic repair is attempted.

## Done means

The panel address is saved, setup explicitly reports the key source, `status`
answers `project.all` read-only, and `verify` exits 0. The full endpoint map and
failure table live in `references/api.md`.
