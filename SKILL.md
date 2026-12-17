---
name: openbot-generic-skills
description: "Repository entry point for OpenBot generic capability skills: set up the shared openbot_skillkit on this host, report repository readiness with the skill catalog and recommended install order, and guide the owner before any skill is installed. Never installs skills automatically."
---

# openbot-generic-skills

Outcome: the shared `openbot_skillkit` is installed or updated on this host, the
repository is registered as a ready skill collection, and the owner receives a
status report listing the skills in the repository with their functions and
recommended install order. The repository never installs, copies or publishes
any skill by itself.

Run every command from the repository root with `python3 bootstrap.py <command>`
(on Windows use `python bootstrap.py <command>`). With no command it runs
`setup`.

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print the repository skill signature, commands, catalog and skillkit source as JSON. |
| `setup [--shared-root PATH] [--json]` | action | Install or update only the shared library, write this repo skill's config and manifest, and print the readiness report. Exit 0 ready, 2 shared folder or answer needed, 1 error. |
| `status [--shared-root PATH] [--json]` | query | Read-only check of the shared install, repo setup state and skill catalog. Exit 0 ready, 2 setup or update needed, 1 invalid install. |
| `gate [--force] [--status] [--shared-root PATH]` | decision | Deterministic routine gate. Last line is JSON `{"wakeAgent": true|false, "reason": "..."}`. Wakes on missing or stale setup, changed repo files or `--force`; `--status` does not write state. |
| `catalog [--json]` | query | List skills in this repo with functions and recommended install order. |
| `verify [--shared-root PATH] [--json]` | query | Re-read the shared install and repo setup. Exit 0 verified, 3 mismatch. |
| `uninstall [--dry-run | --yes] [--shared-root PATH] [--json]` | action | Dry run lists this repo skill's managed data folder; `--yes` removes only `<Shared>/openbot-config/skills/openbot-generic-skills/`. The host shared library and installed skill copies stay untouched. |
| `selftest` | test | Run the offline library tests and every skill's offline selftest. Exit 0 passed, 1 failed. |

Exit codes: 0 success or ready, 1 error or failed check, 2 setup or answer
needed, 3 verification mismatch.

## After clone or pull

Run `python3 bootstrap.py`. It installs or updates the host-wide library at
`<Shared>/openbot-skillkit/lib/openbot_skillkit/` with `install.json` hashes,
then prints the status report. Relay that report to the owner and stop. Do not
install any skill until the owner names one and asks for it.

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
