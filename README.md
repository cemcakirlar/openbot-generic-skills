# openbot-generic-skills

Generic OpenBot skills built as deterministic Python capability sets. Each
skill wraps one capability, decides locally with Python, and calls a model only
when interpretation or wording is actually needed.

## Layout

```text
openbot-generic-skills/
├── AGENTS.md                        # agent entry point: run bootstrap, report, stop
├── CONTRIBUTING.md                  # shared-lib, skill contract, directive, and test guidelines
├── SKILL.md                         # repository skill signature and command guide
├── bootstrap.py                     # repo entry point: setup/status/catalog/availability/gate/doctor...
├── doctor.py                        # genericness and portability gate for repository files
├── pyrefly.toml                     # Pyrefly navigation only (diagnostics off)
├── pyrightconfig.json               # Pylance/Pyright type checking off
├── .github/workflows/ci.yml
├── lib/openbot_skillkit/            # shared library, concept per module
│   ├── paths.py                     # shared config tree and skill folders
│   ├── files.py                     # atomic UTF-8 writes, guarded chmod, safe rmtree
│   ├── console.py                   # CLI parser, exit codes, ASCII-safe JSON output
│   ├── config.py                    # read/save skill config and ownership manifest
│   ├── env.py                       # environment and OpenBot vault key lookup
│   ├── setup.py                     # common setup protocol
│   ├── gates.py                     # deterministic decision gates and state
│   ├── scratch.py                   # per-skill scratch folders and CLI
│   ├── net.py                       # stdlib HTTP/JSON client with redirect refusal
│   ├── sqlite_ro.py                 # read-only SQLite through Path.as_uri()
│   ├── security.py                  # secret pattern detection and line/PEM redaction
│   ├── git_ops.py                   # safe ff-only pulls, index checks, and scoped commits
│   ├── directives.py                # frontmatter, strict templates, and skills-lock helpers
│   ├── uninstall.py                 # safe per-skill data folder removal
│   ├── audit.py                     # secret-redacted rotating JSONL command audit log
│   ├── install.py                   # install/status the host shared copy
│   └── integrations/                # dokploy.py, hindsight.py, openbot.py, and comfyui.py clients
├── skills/
│   ├── dokploy-panel-access/        # Dokploy API skill
│   ├── dokploy-openbot-setup/       # OpenBot host compose lifecycle on Dokploy
│   ├── hindsight-setup/             # operator onboarding + checklist/template
│   ├── hindsight-memory/            # agent memory behavior, bank from AGENTS.md
│   ├── hindsight-value-check/       # read-only memory quality/cost audit
│   └── fleet-sync/                  # register/apply/capture AGENTS.md + profiles with openbot-fleet
│   ├── comfyui-server-access/       # HTTP/WS access to ComfyUI servers (health/run/queue/fetch/upload/discover/request)
│   └── openbot-linked-servers/      # guidance skill for MCP Server links & persistent task threads
└── tests/                           # library, Hindsight integration, doctor tests and fixtures
```

## Common command contract

Every skill exposes one entry point with the same core commands and exit codes
(`0` ok, `1` error, `2` setup or answer needed, `3` verification mismatch).

| Command | Purpose |
| --- | --- |
| `describe` | JSON signature: name, version, commands, config and secret contract. |
| `setup` | Validate inputs, save config and manifest, report readiness; idempotent; supports `--dry-run`. |
| `status` | Read-only readiness check, including a live read-only call where applicable. |
| `gate` | Deterministic routine decision; last line `{"wakeAgent": bool, "reason": "..."}`; `--dry-run` does not write state. |
| capability commands | At least one query or action command; actions support `--dry-run`. |
| `verify` | Re-read the result or connection; `0` verified, `3` mismatch. |
| `uninstall` | Dry run lists the skill's data folder; `--yes` removes only that folder. |
| `selftest` | Offline end-to-end test with temporary paths and a local fake server. |

Modules are grouped by concept and boundary, not by query/action folders. The
query/action distinction stays in function names: `load`/`save`,
`read_state`/`write_state`, `get`/`post`, `inspect`/`uninstall`.

## Checkout location and installing skills

Keep this repository at `developer/openbot-generic-skills` inside the agent's
own workspace. Use the repository URL the owner gave you or the `repo_url`
stored in the host config. On a fresh server, from the workspace root:

```bash
git clone <repo-url> developer/openbot-generic-skills
```

Host-specific repository details live in the host config at
`<Shared>/openbot-config/skills/openbot-generic-skills/config.json`:

```json
{
  "repo_url": "<repository URL>",
  "repo_path": "developer/openbot-generic-skills"
}
```

On first `python3 bootstrap.py` (`setup`), missing values are detected from
`git remote get-url origin` and the workspace-relative checkout path, saved
there, and printed in the status report as `repo url` and `repo path`.
Existing values stay in place; pass `python3 bootstrap.py setup --repo-url
<url> --repo-path <path>` to set them explicitly. `refresh-guide` and installed
skills read this host config, so no owner-specific repository address lives in
repository files.

Only folders under `skills/<slug>/` are installable skills; the root
`SKILL.md` documents the repository entry point. Never copy, rsync, move or
write a skill folder directly into `.agents/skills/` or `.claude/skills/`, and
never create `.openbot-managed.json` by hand. Manual copies show "OpenBot did
not install this skill..." and are not shared with other agents.

When the owner asks to install a skill, run
`python3 bootstrap.py install-guide <slug> --json` and use OpenBot's local
skill tools: `openbot.list_local_skills`; if absent `openbot.create_skill` with
the workspace-relative `sourcePath`; if present `openbot.read_local_skill`
then `openbot.revise_skill` with `skillId`, `expectedRevision` and `sourcePath`;
for another agent `openbot.install_local_skill` with `agentId`, `skillId` and
`revision`; removal only through `openbot.uninstall_skill`. OpenBot requires a
workspace-relative source path inside the agent workspace, for example
`developer/openbot-generic-skills/skills/dokploy-panel-access`.

When the owner asks for the latest version of an already installed skill, for
example `dokploy skill son sürümü al`, pull the checkout
(`git pull --ff-only` when clean), run `python3 bootstrap.py`, then run
`python3 bootstrap.py refresh-guide <slug> --json` and publish the new revision
through `openbot.read_local_skill` and `openbot.revise_skill` with the same
workspace-relative `sourcePath`. `refresh-guide` reads `repo_url` and
`repo_path` from the host config; if the checkout is missing and `repo_url` is
not configured, set it with `python3 bootstrap.py setup --repo-url <url>`.
`revise_skill` installs for the current agent only; use
`openbot.install_local_skill` with `agentId`, `skillId` and the new `revision`
when another agent is also named. Never discard local changes or copy files
into `.agents/skills` or `.claude/skills`.

## Repository entry point

The repository itself behaves like a skill collection using the same shared
library and command contract. Its entry point is the root `bootstrap.py`, and
its own managed state lives at
`<Shared>/openbot-config/skills/openbot-generic-skills/`.

```bash
python3 bootstrap.py                 # default: setup, install/update library and report
python3 bootstrap.py --shared-root /path/to/Shared
python3 bootstrap.py setup --repo-url <url> --repo-path developer/openbot-generic-skills
python3 bootstrap.py status --json   # readiness, setup state and catalog
python3 bootstrap.py catalog --json  # skills, functions and install order
python3 bootstrap.py availability --json  # repo catalog vs workspace install state
python3 bootstrap.py install-guide dokploy-panel-access --json
python3 bootstrap.py refresh-guide dokploy-panel-access --json
python3 bootstrap.py doctor          # genericness gate: 0 clean, 1 findings
python3 bootstrap.py verify          # 0 verified, 3 mismatch
python3 bootstrap.py gate [--dry-run] [--force]
python3 bootstrap.py uninstall [--dry-run | --yes]
python3 bootstrap.py selftest
```

`setup` installs or updates only the shared library, records this repo skill's
config and manifest, then prints a report: ready state, shared library status,
the skills in the repo in recommended install order as a numbered Markdown
table with version and a short description column, and the next step. It never
installs, copies or publishes any skill. `AGENTS.md` tells an agent to run it
after clone or pull, report that status to the owner as the printed table (not
a comma-separated list of names), and stop until the owner asks for a specific
skill.

The catalog scans `skills/*/SKILL.md` frontmatter for `name`, `description` and
integer `order`, and runs each skill's `scripts/skill.py describe` for its
version, summary and functions (`describe --json` keeps the full data).
Skills are listed by ascending `order`, then slug.

`uninstall` removes only the repository skill's managed config/state folder.
The host shared library at `<Shared>/openbot-skillkit/` and any installed skill
copies under `.agents/skills/` or `.claude/skills/` stay untouched. For a full
cleanup, remove installed skill copies first, then the shared library; deleting
the shared library first breaks installed skills until bootstrap runs again.

## Catalog and install-state questions

`catalog --json` lists the repository's skills in recommended install order.
`availability --json` answers what is missing or differs in one agent workspace:
it reads `<workspace>/.openbot/skills-lock.json` (pass `--workspace PATH` or
`--lock PATH` when needed), hashes each repo skill folder and reports
`not_installed_slugs`, `installed_different_slugs` (installed from an older or
different source), `installed_matching_slugs` and `other_installed_slugs`.
Agents use `catalog` for questions like "yeni ne skill var" and `availability`
for "kurulu olmayan ne skill var"; neither command installs or refreshes
anything by itself.

Without `--json`, `catalog`, `setup`, `status` and `availability` print numbered
Markdown tables with `#`, `Skill`, `Version` and `Description` columns in
recommended install order. `availability` adds an `Install state` column and
lists other installed skills outside this repo in a separate table. Agents
relay the table as printed and keep the row numbers, so the owner can approve
an install by number; never collapse the table into a comma-separated line of
names.

## Hindsight skills

Three focused skills share `lib/openbot_skillkit/integrations/hindsight.py` and
are listed in dependency order after the independent `dokploy-panel-access`:

- **`hindsight-setup`** (`order: 20`): operator-only host onboarding. It asks
  the owner (or reads config/env) for a Hindsight base URL reachable from the
  target host, probes `/health` and banks with `probe`/`setup`, and provides
  `banks`, `create-bank` (dry-run supported) and `import-template` (dry-run
  supported). It does not assume Docker, a single service name, or a fixed
  network layout. Optional Bearer auth uses `api_key_env` from the environment
  or OpenBot Vault. It must come before `hindsight-memory` because it registers
  the host MCP server, creates the bank, installs the memory skill on selected
  agents and writes the `AGENTS.md` bank line; without enrollment the memory
  skill exits with status `2` ("enrollment needed").
- **`hindsight-memory`** (`order: 30`): long-term memory behavior rules; the
  bank id comes from the agent workspace `AGENTS.md` section
  `## Hindsight memory`. The deterministic CLI verifies assignment, gate and
  manifest; no host config keys.
- **`hindsight-value-check`** (`order: 40`): deterministic read-only quality,
  cost and stale-fact audit (`report`), with setup, status, gate, verify,
  uninstall and offline selftest. Config lives under
  `<Shared>/openbot-config/skills/hindsight-value-check/` with
  `golden-questions.json` and probe state. It needs a working setup and real
  usage data, so it comes last.

Each skill folder is installable only through OpenBot local skill tools using
`install-guide` / `refresh-guide`; bootstrap never installs them.

## Genericness gate (`doctor`)

`python3 bootstrap.py doctor` checks the working tree files that git does not
ignore (tracked and untracked non-ignored files) and fails with exit `1` when
it finds host-specific data that does not belong in a generic public
repository:

- concrete repository URLs or git remotes on code hosting domains, in
  `git clone` commands, or ending in `.git`, and URLs with embedded credentials
- personal email addresses
- absolute, temp, Windows, UNC and legacy per-user paths
- POSIX-only shell snippets such as `chmod 600`, `export NAME=` or `nohup`
- token, API key, private key and inline credential patterns
- private network and tailnet addresses
- UUIDs and agent, chat, session or local-skill identifiers
- values from the host config's `repo_url` (and a non-default `repo_path`)
  leaking into repository files

Placeholders such as `<repo-url>`, `<Shared>`, `<Shared path>`,
`developer/openbot-generic-skills`, reserved example domains (`example.com`,
`example.test`, `.example`) and loopback addresses (`127.0.0.1`, `localhost`)
pass. Public documentation URLs outside code hosting domains are allowed. The
gate never hardcodes an owner name or repository URL; host config values are
read at runtime when available, otherwise the leak check is reported as
skipped. Findings never echo matched secret values.

The gate proves itself against `tests/doctor.fixtures`: every `expect  v`
sample must pass and every `expect  x` sample must be flagged. A missing or
broken fixture suite fails the gate. `tests/test_doctor.py` also verifies
rule coverage and host config leakage. The command is read-only, works without
host config (for example in CI), and scans `doctor.py` and the tests themselves
as well. `bootstrap.py selftest` and the manual CI workflow both run it.

## Shared library on the host

OpenBot copies only each skill folder into an agent's `.agents/skills/<slug>/`
or `.claude/skills/<slug>/`; the repository's `lib/` is not copied. The
repository therefore acts as a small installer for the shared library, with
`AGENTS.md` as the agent entry point and `bootstrap.py` as its skill-like CLI.

`bootstrap.py setup` copies the package to
`<Shared>/openbot-skillkit/lib/openbot_skillkit/` and writes
`<Shared>/openbot-skillkit/install.json` with file hashes. It swaps a staged
copy into place and leaves an unchanged install untouched. No separate skill is
needed for installation, and no skill is installed by bootstrap.

Every skill ships `scripts/skillkit_bootstrap.py` and resolves the shared
package in this order:

1. `OPENBOT_SKILLKIT_PATH` (a directory containing `openbot_skillkit/`). An
   invalid override fails closed instead of falling through silently.
2. The repository's `lib/` when running from a checkout.
3. `<Shared>/openbot-skillkit/lib/`, discovered from `--shared-root`,
   `OPENBOT_SKILLS_HOME`/`OPENBOT_SHARED_DIR`/`OPENBOT_HOME`, the script's
   OpenBot root, the current directory's OpenBot root, or `~/OpenBot/Shared`.

If no usable copy is found, or `SKILLKIT_API` does not match the skill, the
skill prints `ASK:` (or JSON when `--json` is passed) and exits `2` instead of
failing with an import traceback. No automatic repair is attempted: the message
leaves the choice to the owner with numbered recovery options (run
`bootstrap.py --shared-root` from an existing clone, clone the repository first
if needed, or point `OPENBOT_SKILLKIT_PATH` at a valid copy). JSON output adds
`recovery: {"automatic": false, "kind": "...", "options": [...]}`.

If the checkout's own `lib/openbot_skillkit/` source is missing or unusable,
`bootstrap.py` itself fails the same way with `ASK:` or `--json` status
`repo_lib_missing`/`repo_lib_unusable`, offering restore (`git checkout --
lib`), re-clone, then bootstrap, and exits `2` without changing anything.

## Cross-platform rules

`lib/openbot_skillkit` uses only the Python standard library and supports Linux,
macOS and Windows:

- Locations come from `pathlib`, `tempfile` and the shared root argument or
  `OPENBOT_SKILLS_HOME`; no POSIX-only paths.
- Text files are read and written as UTF-8 with LF newlines. JSON written to the
  console is ASCII-safe, and UTF-8 stdin is decoded through the binary buffer so
  piped payloads survive Windows code pages.
- Writes are atomic via a same-directory temporary file and `os.replace`.
- `chmod` is best-effort on POSIX and skipped on Windows.
- Directory removal clears read-only entries on Windows; uninstall refuses
  symlinks and escaping paths.
- Subprocesses use `sys.executable` and argument lists, never `shell=True`.
- Read-only SQLite connections use `Path.as_uri()` plus `?mode=ro`, handling
  spaces, Unicode and Windows drive letters.
- Uninstall and scratch guards use resolved-path containment checks.

## Pilot: dokploy-panel-access

See [skills/dokploy-panel-access/SKILL.md](skills/dokploy-panel-access/SKILL.md)
for the full command guide and [references/api.md](skills/dokploy-panel-access/references/api.md)
for the endpoint map. Highlights:

- Config keys: `panel_url` and `api_key_env` (default `DOKPLOY_API_KEY`). The key
  value is never stored in config or printed.
- Key lookup checks the environment variable first, then `OPENBOT_VAULT_DIR`,
  then the single matching entry under the OpenBot `userData` vault
  (`~/Library/Application Support/OpenBot/agent-api-keys/.vault/*/` on macOS,
  `%APPDATA%/OpenBot/agent-api-keys/.vault/*/` on Windows,
  `$XDG_CONFIG_HOME/OpenBot/agent-api-keys/.vault/*/` or
  `~/.config/OpenBot/agent-api-keys/.vault/*/` on Linux).
  Multiple matches are reported as ambiguous.
- Setup never passes silently: it reports whether the key came from the
  environment or vault, and exits 2 with `ASK:` when the key is missing.
- `status` and `verify` call only `project.all` (read-only); `post` supports
  `--dry-run`, which prints field names only.
- `uninstall` touches only `<Shared>/openbot-config/skills/dokploy-panel-access/`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for shared-library-first rules, the skill
command contract, optional `directives/` templates, portability/security checks,
and test requirements.

## Tests

Run locally from the repository root:

```bash
python3 bootstrap.py selftest
```

That runs the library tests (`python3 -m unittest discover -s tests -v`),
every skill's offline selftest and `python3 bootstrap.py doctor`. The
individual steps also work on their own:

```bash
python3 -m unittest discover -s tests -v
python3 skills/dokploy-panel-access/scripts/skill.py selftest
python3 skills/dokploy-openbot-setup/scripts/skill.py selftest
python3 skills/hindsight-memory/scripts/skill.py selftest
python3 skills/hindsight-setup/scripts/skill.py selftest
python3 skills/hindsight-value-check/scripts/skill.py selftest
python3 bootstrap.py doctor
```

All checks are offline. They create temporary shared roots, strip real Dokploy
and OpenBot environment variables, point vault lookup at a temporary folder, use
a fake HTTP server on `127.0.0.1` with a fake key, and install the shared
library into temporary host trees. They also cover the repository entry point
(setup/status/catalog/describe/gate/verify/uninstall, catalog ordering and
keeping skill copies untouched), copy the skill outside the repository to prove
that host-installed skills resolve the shared package, ask for `bootstrap.py`
when it is missing, reject an invalid override, and reject an incompatible
`SKILLKIT_API`. `tests/test_doctor.py` and `tests/doctor.fixtures` prove that
the genericness gate catches each forbidden pattern and accepts placeholders.

## CI

`.github/workflows/ci.yml` is manual-only so ordinary pushes stay fast. Run it
for significant changes (shared library, bootstrap, skill scripts, tests or CI)
from the Actions tab or with:

```bash
gh workflow run ci.yml
```

It runs `python bootstrap.py selftest` on Linux, Windows and macOS, which covers
the library tests, every skill's offline selftest and the genericness doctor
gate; new skills under `skills/` are picked up automatically. On a public
repository standard GitHub-hosted runners are free for every operating system;
on a private
repository the manual trigger avoids spending included Actions compute usage on
routine pushes.
