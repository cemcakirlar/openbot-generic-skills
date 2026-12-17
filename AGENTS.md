# Working in openbot-generic-skills

This repository is the source of truth for OpenBot's generic capability skills
and their shared Python library, `openbot_skillkit`. The repository itself is
the installer entry point: read this file first, then install or update the
host library before using the skills. Individual skills keep their own
`SKILL.md`; this file starts the repository-level setup.

## After clone or pull

Run from the repository root:

```bash
python3 bootstrap.py
```

- On a standard OpenBot host the script finds the host `Shared` folder itself.
  If it asks, pass `--shared-root <Shared path>`, for example
  `python3 bootstrap.py --shared-root /data/OpenBot/Shared`.
- The script installs or updates
  `<Shared>/openbot-skillkit/lib/openbot_skillkit/` and writes
  `<Shared>/openbot-skillkit/install.json` with file hashes.
- It is idempotent: an unchanged copy reports `up to date` and is left
  untouched. Run it again after every pull that changes
  `lib/openbot_skillkit/`.
- `python3 bootstrap.py status` checks integrity and whether the host copy
  matches this checkout. `--json` gives machine-readable output on both
  commands.
- No separate skill is needed for this step. The script uses only the Python
  standard library and this checkout.

## How installed skills find the library

OpenBot copies only a skill's own folder into `.agents/skills/<slug>/` and
`.claude/skills/<slug>/`, not this repository's `lib/`. Each skill's
`scripts/skill.py` resolves `openbot_skillkit` in this order:

1. `OPENBOT_SKILLKIT_PATH`: a directory that contains `openbot_skillkit/`.
2. This repository's `lib/` when the skill runs from a checkout.
3. `<Shared>/openbot-skillkit/lib/` installed by `bootstrap.py`.

If the library is missing, unusable, or its `SKILLKIT_API` does not match the
skill, the skill prints `ASK:` with the install command and exits `2` instead
of failing with an import traceback. After changing the library, run
`bootstrap.py` so installed skill copies use the new shared copy.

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
- New skills follow the common command contract in `README.md` and include
  `scripts/skillkit_bootstrap.py` so installed copies can find the shared
  library. Add each skill's `scripts` folder to `pyrefly.toml` `search-path` so
  editor diagnostics resolve its sibling imports.
