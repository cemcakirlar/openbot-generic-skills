---
name: openbot-generic-skills
description: "Repository entry point for OpenBot generic capability skills: set up the shared openbot_skillkit on this host, report repository readiness with the skill catalog and recommended install order, and guide the owner before any skill is installed. Never installs skills automatically."
---

# openbot-generic-skills

Outcome: the shared `openbot_skillkit` is installed or updated on this host, the
repository is registered as a ready skill collection, and the owner receives a
status report listing the skills in the repository in recommended install order
as a numbered Markdown table with version and a short description column. The
repository never installs, copies or publishes any skill by itself.

Keep this checkout at `developer/openbot-generic-skills` inside your own agent
workspace. Use the repository URL the owner gave you or the `repo_url` in the
host config at
`<Shared>/openbot-config/skills/openbot-generic-skills/config.json`. On a
fresh server, from the workspace root:

```bash
git clone <repo-url> developer/openbot-generic-skills
```

Run every command from the repository root with `python3 bootstrap.py <command>`
(on Windows use `python bootstrap.py <command>`). With no command it runs
`setup`.

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print the repository skill signature, commands, catalog, install guidance and skillkit source as JSON. |
| `setup [--shared-root PATH] [--repo-url URL] [--repo-path PATH] [--dry-run] [--json]` | action | Install or update only the shared library, write this repo skill's host config and manifest (recording `repo_url` and `repo_path` when detected or passed), and print the readiness report. Exit 0 ready, 2 shared folder or answer needed, 1 error. |
| `status [--shared-root PATH] [--json]` | query | Read-only check of the shared install, repo setup state and skill catalog. Exit 0 ready, 2 setup or update needed, 1 invalid install. |
| `gate [--force] [--dry-run] [--shared-root PATH]` | decision | Deterministic routine gate. Last line is JSON `{"wakeAgent": true|false, "reason": "..."}`. Wakes on missing or stale setup, changed repo files or `--force`; `--dry-run` does not write state. |
| `doctor [--shared-root PATH] [--json]` | query | Read-only genericness and portability gate. Flags concrete repository URLs/remotes, personal emails, absolute host paths, OS-only shell snippets, secrets, private addresses, OpenBot identifiers and leaked host config values; placeholders and example.test domains pass. Exit 0 clean, 1 findings or broken fixtures. |
| `audit [--skill SLUG] [--entry-command CMD] [--since DUR] [--limit N] [--failed-only] [--shared-root PATH] [--json]` | query | Read the append-only, secret-redacted command audit log at `<Shared>/openbot-config/logs/audit.jsonl` (newest first). |
| `catalog [--json]` | query | List skills in this repo in recommended install order as a numbered Markdown table with version and a short description column. |
| `availability [--workspace PATH] [--lock PATH] [--json]` | query | Compare the repo catalog with this workspace's `.openbot/skills-lock.json` and print a numbered table in recommended install order with `Install state` and `Description` columns: `not_installed`, `installed_different`, `installed_matching` and `other_installed`. Exit 0 listed, 2 workspace or lock needed, 1 invalid lock. |
| `install-guide [SLUG] [--json]` | query | Print the exact OpenBot local skill tool steps and workspace-relative `sourcePath` for installing a skill. Never copies files. |
| `refresh-guide [SLUG] [--shared-root PATH] [--json]` | query | Print the pull, bootstrap and OpenBot local skill tool steps to refresh an installed skill from this repo. Never copies files. |
| `verify [--shared-root PATH] [--json]` | query | Re-read the shared install and repo setup. Exit 0 verified, 3 mismatch. |
| `uninstall [--dry-run | --yes] [--shared-root PATH] [--json]` | action | Dry run lists this repo skill's managed data folder; `--yes` removes only `<Shared>/openbot-config/skills/openbot-generic-skills/`. The host shared library and installed skill copies stay untouched. |
| `selftest` | test | Run the offline library tests, every skill's offline selftest and the doctor gate. Exit 0 passed, 1 failed. |

Exit codes: 0 success or ready, 1 error or failed check, 2 setup or answer
needed, 3 verification mismatch.

## After clone or pull

Run `python3 bootstrap.py`. It installs or updates the host-wide library at
`<Shared>/openbot-skillkit/lib/openbot_skillkit/` with `install.json` hashes,
detects `repo_url` from `git remote get-url origin` and `repo_path` from the
workspace-relative checkout, saves missing values in the host config at
`<Shared>/openbot-config/skills/openbot-generic-skills/config.json`, then
prints the status report including `repo url` and `repo path`. The skill
catalog in that report is a numbered Markdown table (`#`, `Skill`, `Version`,
`Description`) in recommended install order. Relay that report to the owner as
printed, never as a comma-separated list of names, and stop. Do not install any
skill until the owner names one and asks for it. Use `--repo-url` or
`--repo-path` with `setup` to override the detected values; the repository
source contains no owner-specific addresses.

## Catalog and install-state questions

Report every skill list to the owner as a Markdown table in recommended install
order, never as a comma-separated line of names. Keep the row numbers and a
short description column so the owner can approve an install by number (for
example "install skill 1").

- `yeni ne skill var`, `hangi skilller var`: run `python3 bootstrap.py catalog --json` and present only the repository catalog in recommended install order as a table with columns `#`, `Skill`, `Version` and `Description`.
- `kurulu olmayan ne skill var`, `hangi skilller kurulu değil`: run `python3 bootstrap.py availability --json`; relay the repo skills as a table with columns `#`, `Skill`, `Version`, `Install state` and `Description`, then other installed skills outside this repo as `Skill`, `Revision` and `Description`. If it asks for a workspace, pass `--workspace <workspace path>`. Do not guess from `openbot.list_local_skills`; never install without the owner asking.
- `openbot-generic-skills güncelle`, `yenilikleri kontrol et`: check `git status --short`, record the old `HEAD`, pull with `git pull --ff-only` when clean, run `python3 bootstrap.py` (updates `openbot_skillkit`), run `python3 bootstrap.py availability --json`, summarize new commits from `git log --oneline <old>..HEAD` and `CHANGELOG.md`, present the `availability` table showing `not_installed` and `installed_different_source` (behind/differs from repo) skills, and **immediately ask the owner for confirmation** to refresh any behind installed skills with `refresh-guide` (waiting for approval before calling `revise_skill` or `create_skill`).

## Hindsight skills

Three focused Hindsight skills share `lib/openbot_skillkit/integrations/hindsight.py`
and are listed in recommended install order: `hindsight-setup` (order 20;
operator onboarding, probes and asks for a reachable base URL instead of
assuming Docker, enrolls agents and installs the memory skill), `hindsight-memory`
(order 30; agent behavior, bank from workspace `AGENTS.md`) and
`hindsight-value-check` (order 40; read-only memory quality, cost and stale-fact
audit that needs a working setup and real usage data). Setup must come before
memory: without enrollment the memory skill stops and says so. Each skill's
`SKILL.md` covers its setup, commands and failure paths.

## Checking repository genericness

Before pushing a change to this public repository, run:

```bash
python3 bootstrap.py doctor
```

It scans the working tree files that git does not ignore for host-specific
data and fails with exit `1` on any finding or broken fixture case in
`tests/doctor.fixtures`. Keep repository files generic: use `<repo-url>`,
`<Shared>`, `example.test` domains and relative or `~` paths. Host-specific
repository details belong only in the host config at
`<Shared>/openbot-config/skills/openbot-generic-skills/config.json`; when that
config exists, `doctor` also fails if its `repo_url` (or a non-default
`repo_path`) appears in repository files. The gate is read-only and works in
CI without host config. See [README.md](README.md#genericness-gate-doctor) for
the full rule list.

## Installing a skill through OpenBot

Only folders under `skills/<slug>/` are installable skills; this root `SKILL.md`
is repository documentation. Never copy, rsync, move or write a skill folder
into `.agents/skills/` or `.claude/skills/` by hand, and never create
`.openbot-managed.json` manually. Manual copies show "OpenBot did not install
this skill..." and are not shared with other agents.

When the owner asks to install a skill:
1. Run `python3 bootstrap.py install-guide <slug> --json`.
2. Call `openbot.list_local_skills` and match the slug.
3. If absent, call `openbot.create_skill` with the workspace-relative
   `sourcePath` from the guide (for example
   `developer/openbot-generic-skills/skills/dokploy-panel-access`). This saves
   it to the shared local skill library and installs it for this agent.
4. If present, call `openbot.read_local_skill` for `skillId` and `version`, then
   call `openbot.revise_skill` with `skillId`, `expectedRevision=version` and
   the same `sourcePath`.
5. For another agent, call `openbot.install_local_skill` with `agentId`,
   `skillId` and `revision`. Never copy files to that agent.
6. Remove installed skills with `openbot.uninstall_skill`, never by deleting
   folders under `.agents/skills/` or `.claude/skills/`.

## Refreshing an installed skill

When the owner says `dokploy skill son sürümü al`, `dokploy skillini güncelle`
or otherwise asks for the latest version of a repo skill, refresh it without
waiting for the full command list:

1. In the checkout at `developer/openbot-generic-skills` inside your own
   workspace, run `git status --short` and then `git pull --ff-only` when clean.
   If the checkout is missing, clone it there from the `repo_url` in the host
   config or the URL the owner gave you, then run `python3 bootstrap.py` so the
   host config is written. If it has local changes or cannot fast-forward, stop
   and report rather than discarding work.
2. Run `python3 bootstrap.py` from the repository root to update the shared
   library and repo state.
3. Run `python3 bootstrap.py refresh-guide <slug> --json`, then follow it with
   `openbot.list_local_skills`, `openbot.read_local_skill` and
   `openbot.revise_skill` using `expectedRevision=version` and the
   workspace-relative `sourcePath` (or `openbot.create_skill` if the slug is
   absent).
4. `revise_skill` installs for this agent only. Use
   `openbot.install_local_skill` with `agentId`, `skillId` and the new
   `revision` only when the owner also asks to update another agent. Report the
   skill version and new revision.

## Installed skills and the shared library

The shared library resolution order for installed skill copies is
`OPENBOT_SKILLKIT_PATH`, then a repository checkout's `lib/`, then the host
shared install. If it is missing, unreadable or API-incompatible, the skill
prints `ASK:` (or JSON with `recovery.automatic = false`) and exits 2 with
numbered recovery options: bootstrap from an existing clone, clone the repo
first if missing, or point `OPENBOT_SKILLKIT_PATH` at a valid copy. The skill
does not repair anything automatically; the owner chooses. For a full cleanup,
remove installed skill copies before deleting the shared library manually.

## Catalog metadata

Each `skills/<slug>/SKILL.md` frontmatter holds `name`, `description` and an
integer `order` for the recommended install order. `bootstrap.py` also reads
each skill's `scripts/skill.py describe` output for its version, summary and
functions. See [README.md](README.md) for the shared library modules and
cross-platform rules.
