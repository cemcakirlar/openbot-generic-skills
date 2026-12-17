# Working in openbot-generic-skills

This repository is the source of truth for OpenBot's generic capability skills
and their shared Python library, `openbot_skillkit`. The repository itself
works like a skill collection with the standard entry point `bootstrap.py`:
it handles repository setup, status, gate, verify, catalog, uninstall and
selftest through `lib/openbot_skillkit`. Individual skills keep their own
`SKILL.md`; this file starts the repository-level workflow.

## After clone or pull

Run from the repository root:

```bash
python3 bootstrap.py
```

- On a standard OpenBot host the script finds the host `Shared` folder itself.
  If it asks, pass `--shared-root <Shared path>`, for example
  `python3 bootstrap.py --shared-root /data/OpenBot/Shared`.
- `setup` is the default command. It installs or updates only
  `<Shared>/openbot-skillkit/lib/openbot_skillkit/`, writes
  `<Shared>/openbot-skillkit/install.json` with file hashes, and records this
  repo skill's own config and manifest under
  `<Shared>/openbot-config/skills/openbot-generic-skills/`.
- It is idempotent: an unchanged library reports `up to date` and is left
  untouched. Run it again after every pull that changes
  `lib/openbot_skillkit/`.
- It then prints the status report: readiness, the skills in this repo with
  their functions, and the recommended install order.
- **Report that status to the owner and stop.** Do not install, copy, publish
  or modify any skill under `.agents/skills/` or `.claude/skills/` unless the
  owner explicitly names a skill and asks for it. `bootstrap.py` never installs
  skills.
- Repository commands follow the same contract as skills: `describe`, `setup`
  (default), `status`, `gate`, `catalog`, `verify`, `uninstall`, `selftest`.
  Use `--json` on commands that support it for machine-readable output.
- `python3 bootstrap.py status` is read-only and reports the shared install,
  repo setup state and catalog. `verify` exits `3` when the host copy is
  missing or out of date. `gate` prints the deterministic `wakeAgent` decision.
  `uninstall` removes only the repo skill's managed data folder, not the host
  shared library or installed skill copies. For a full cleanup, remove
  installed skill copies before deleting the shared library manually.
- No separate skill is needed for setup. The script uses only the Python
  standard library and this checkout. If this checkout's own `lib/` source is
  missing or broken, `bootstrap.py` prints `ASK:` (or JSON with `--json`) with
  recovery options and exits `2` without changing anything.

## How installed skills find the library

OpenBot copies only a skill's own folder into `.agents/skills/<slug>/` and
`.claude/skills/<slug>/`, not this repository's `lib/`. Each skill's
`scripts/skill.py` resolves `openbot_skillkit` in this order:

1. `OPENBOT_SKILLKIT_PATH`: a directory that contains `openbot_skillkit/`.
2. This repository's `lib/` when the skill runs from a checkout.
3. `<Shared>/openbot-skillkit/lib/` installed by `bootstrap.py`.

If the library is missing, unusable, or its `SKILLKIT_API` does not match the
skill, the skill prints `ASK:` with numbered recovery options and exits `2`
instead of failing with an import traceback. No automatic repair is attempted:
it asks the owner to run bootstrap from an existing clone, clone the repo first
if needed, or set `OPENBOT_SKILLKIT_PATH` to a valid copy. After changing the
library, run `bootstrap.py` so installed skill copies use the new shared copy.

## Editing rules

- Make source changes in this repository; never edit installed copies under
  `.agents/` or `.claude/` by hand.
- Keep `lib/openbot_skillkit` Python standard-library only and compatible with
  Linux, macOS and Windows.
- Keep scripts deterministic; call a model only when interpretation or wording
  is actually required.
- Never store secrets in config, docs, logs or tests. Tests use temporary
  folders, isolated environment variables and fake keys.
- Run the offline checks before pushing:

```bash
python3 -m unittest discover -s tests -v
python3 skills/dokploy-panel-access/scripts/skill.py selftest
```

- CI is manual-only so pushes stay fast. Run `gh workflow run ci.yml` (or use
  the Actions tab) for significant changes such as library, bootstrap, skill
  script, test or workflow edits, then check the result.
- New skills follow the common command contract in `README.md`, include
  `scripts/skillkit_bootstrap.py` so installed copies can find the shared
  library, and set an integer `order` in `SKILL.md` frontmatter for the
  recommended install order. The repository catalog discovers them
  automatically. Pyrefly diagnostics are disabled repository-wide by
  `pyrefly.toml`, so no per-skill search-path entries are needed.
