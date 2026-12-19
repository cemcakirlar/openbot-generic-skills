# Working in openbot-generic-skills

This repository is the source of truth for OpenBot's generic capability skills
and their shared Python library, `openbot_skillkit`. The repository itself
works like a skill collection with the standard entry point `bootstrap.py`:
it handles repository setup, status, gate, doctor, verify, catalog,
availability, install-guide, refresh-guide, uninstall and selftest through
`lib/openbot_skillkit` and `doctor.py`.
Individual skills keep their own `SKILL.md`; this file starts the
repository-level workflow.

## Where this checkout lives

Clone or keep this repository **directly** at `developer/openbot-generic-skills`
inside your **own** agent workspace (do not clone into the workspace root and
move it afterwards), never in another agent's workspace and never in
`.agents/skills/` or `.claude/skills/`. Use the repository URL the owner gave
you, or the `repo_url` already recorded in the host config at
`<Shared>/openbot-config/skills/openbot-generic-skills/config.json`. On a
fresh server, from your workspace root run:

```bash
git clone <repo-url> developer/openbot-generic-skills
```

## After clone or pull

Run from the repository root:

```bash
python3 bootstrap.py
```

- On a standard OpenBot host the script finds the host `Shared` folder itself.
  If it asks, pass `--shared-root <Shared path>`, for example
  `python3 bootstrap.py --shared-root /path/to/OpenBot/Shared`.
- `setup` is the default command. It installs or updates only
  `<Shared>/openbot-skillkit/lib/openbot_skillkit/`, writes
  `<Shared>/openbot-skillkit/install.json` with file hashes, and records this
  repo skill's own config and manifest under
  `<Shared>/openbot-config/skills/openbot-generic-skills/`.
- The repo skill's host config at
  `<Shared>/openbot-config/skills/openbot-generic-skills/config.json` holds
  host-specific repository details instead of this repo hardcoding any
  address: `repo_url` and `repo_path`. On first setup the missing values are
  detected from `git remote get-url origin` and the workspace-relative
  checkout path; existing values are kept. Pass `--repo-url <url>` or
  `--repo-path <path>` to `setup` to set them explicitly, for example when the
  checkout has no origin remote. The status report prints `repo url` and
  `repo path`, and agents read this host config when they need the repository
  location.
- It is idempotent: an unchanged library reports `up to date` and is left
  untouched. Run it again after every pull that changes
  `lib/openbot_skillkit/`.
- It then prints the status report: readiness, the skill catalog as a numbered
  Markdown table in recommended install order (`#`, `Skill`, `Version`,
  `Description`), and the next step.
- **Report that status to the owner and stop.** Relay skill lists as the
  Markdown table printed by `bootstrap.py`, never as a comma-separated line of
  names; keep the recommended install order and the row numbers. Do not install,
  copy, publish or modify any skill under `.agents/skills/` or
  `.claude/skills/` unless the owner explicitly names a skill and asks for it.
  `bootstrap.py` never installs skills.

## Syncing and self-discovering changes

When the owner asks to update the repository or check what changed (for example
`openbot-generic-skills güncelle`, `yenilikleri kontrol et`, or `sync
openbot-generic-skills`), discover what is new for this workspace automatically
without needing per-skill instructions:

1. Check `git status --short`. When clean, record `old=$(git rev-parse --short HEAD)`
   and run `git pull --ff-only` (if dirty or non-fast-forward, stop and report).
2. Run `python3 bootstrap.py` from the repository root so `<Shared>/openbot-skillkit/lib/`
   is updated if `lib/openbot_skillkit/` changed.
3. Run `python3 bootstrap.py availability --json` to compare the repo catalog
   against this workspace's `.openbot/skills-lock.json` and see which skills
   are `not_installed` (new) or `installed_different_source` (newer/changed).
4. If `HEAD` moved, read `git log --oneline <old>..HEAD` and `[Unreleased]` in
   `CHANGELOG.md` to summarize what changed.
5. Present the numbered `availability` Markdown table (`#`, `Skill`, `Version`,
   `Install state`, `Description`) alongside the change summary so the owner
   sees both new skills (`not_installed`) and installed skills that are behind
   (`installed_different_source`).
6. **Proactively ask to update behind skills and wait for approval:** If any
   installed skill has `installed_different_source` (behind/differs from repo),
   explicitly list those installed skills right after the table and ask the
   owner for confirmation to refresh them (`refresh-guide` → `revise_skill`);
   also mention any new `not_installed` skills if they want them installed.
   Never run `create_skill` or `revise_skill` before the owner confirms, and
   run `refresh-guide` right away once approved.
- Repository commands follow the same contract as skills: `describe`, `setup`
  (default), `status`, `gate`, `doctor`, `audit`, `catalog`, `availability`,
  `install-guide`, `refresh-guide`, `verify`, `uninstall`, `selftest`. Use
  `--json` on commands that support it for machine-readable output.
- `python3 bootstrap.py status` is read-only and reports the shared install,
  repo setup state and catalog. `verify` exits `3` when the host copy is
  missing or out of date. `gate` prints the deterministic `wakeAgent` decision.
  `doctor` is the read-only genericness and portability gate: it scans
  tracked and untracked non-ignored files for concrete repository URLs, emails,
  absolute host paths, OS-only shell snippets, secrets, private addresses,
  OpenBot identifiers and leaked host config values; placeholders such as
  `<repo-url>`, `<Shared>`, `example.test` and `127.0.0.1` pass. It exits `1`
  on findings or broken fixtures in `tests/doctor.fixtures` and never echoes
  matched secret values.
  `uninstall` removes only the repo skill's managed data folder, not the host
  shared library or installed skill copies. For a full cleanup, remove
  installed skill copies before deleting the shared library manually.
- No separate skill is needed for setup. The script uses only the Python
  standard library and this checkout. If this checkout's own `lib/` source is
  missing or broken, `bootstrap.py` prints `ASK:` (or JSON with `--json`) with
  recovery options and exits `2` without changing anything.

## Answering "what skills exist" and "what is not installed"

Present every skill list to the owner as a Markdown table in recommended
install order, never as a comma-separated line of names. Include a short
description column with the skill's summary, keep the row numbers so the owner
can approve an install by number (for example "install skill 1"), and relay the
table printed by `bootstrap.py` instead of collapsing it into a sentence.

When the owner asks `yeni ne skill var`, `hangi skilller var`, "what skills are
in the repo" or similar, run `python3 bootstrap.py catalog --json` and answer
only from that repository catalog, in recommended install order, as a Markdown
table with columns `#`, `Skill`, `Version` and `Description`. Do not claim a
skill is installed just because it is in the catalog.

When the owner asks `kurulu olmayan ne skill var`, `hangi skilller kurulu değil`,
"what is missing" or similar, run:

```bash
python3 bootstrap.py availability --json
```

It reads this agent workspace's `.openbot/skills-lock.json` from the workspace
that holds the checkout (pass `--workspace <workspace path>` or `--lock <path>`
when the checkout is elsewhere). Relay one numbered table in recommended
install order with columns `#`, `Skill`, `Version`, `Install state` and
`Description`, then a separate `Skill` / `Revision` / `Description` table for
other installed skills outside this repo. Install states:

- `not_installed` (`not_installed_slugs`): repo skills absent from this
  workspace;
- `installed_from_repo` (`installed_matching_slugs`): repo skills matching this
  checkout;
- `installed_different_source` (`installed_different_slugs`): repo skills that
  are installed but whose file hashes do not match the current repo checkout
  (an older revision or another source), so refresh them through OpenBot local
  skill tools only if the owner wants this repo version;
- `other_installed_slugs`: installed skills that are not from this repo.

If `availability` answers `workspace_needed` or `lock_missing`, ask for the
agent workspace path or pass `--workspace`. Never guess installed state from
memory or from `openbot.list_local_skills` alone; that lists the shared local
library, not what is installed in this workspace. Do not install or refresh any
skill unless the owner asks for it.

## Hindsight skills

This repo carries three separate generic skills built around the shared
`lib/openbot_skillkit/integrations/hindsight.py` client. Their `SKILL.md`
`order` values put them after the independent `dokploy-panel-access` (order 10)
in dependency order:

- `hindsight-setup` (order 20): operator-only host onboarding; asks the owner
  for a Hindsight base URL reachable from the target host instead of assuming
  Docker or a fixed service name, probes `/health` and banks, then guides MCP,
  bank creation, template import, installing the memory skill and verification.
  It must come before `hindsight-memory` because the memory skill has no bank
  and no Hindsight tools until the agent is enrolled.
- `hindsight-memory` (order 30): agent behavior rules, bank id from workspace
  `AGENTS.md`;
- `hindsight-value-check` (order 40): read-only deterministic memory quality,
  cost and stale-fact audit with golden questions; it needs a working setup and
  real usage data, so it stays last.

Each has its own `SKILL.md`, `scripts/skill.py`, `scripts/selftest.py` and
`scripts/skillkit_bootstrap.py`. Install or refresh them only with OpenBot local
skill tools through `install-guide` / `refresh-guide`, like any other skill in
this repo. The refresh phrase flow works for them too, for example
`hindsight-value-check skill son sürümü al`.

## Installing a skill (OpenBot local skill tools only)

Only folders under `skills/<slug>/` are installable skills. The repo-root
`SKILL.md` documents this repository entry point and is not installed as a
skill.

Never copy, rsync, move, or write a skill folder directly into
`.agents/skills/` or `.claude/skills/`, and never create `.openbot-managed.json`
by hand. OpenBot marks such manual copies with "OpenBot did not install this
skill..." and they are not in the shared local skill library, so other agents
cannot install them. OpenBot must perform every skill installation.

When the owner asks to install a skill (for example "install skill 1"):
1. Map the number to the `#` row in the latest reported table or
   `python3 bootstrap.py catalog --json`, which follow recommended install
   order.
2. Run `python3 bootstrap.py install-guide <slug> --json` and follow it.
3. Use OpenBot's local skill tools exactly:
   - `openbot.list_local_skills` to check whether the slug already exists.
   - If absent: `openbot.create_skill` with `sourcePath` set to the
     workspace-relative folder, for example
     `developer/openbot-generic-skills/skills/dokploy-panel-access`. It saves
     the skill to the shared local skill library and installs it for this
     agent.
   - If present: `openbot.read_local_skill` for `skillId` and `version`, then
     `openbot.revise_skill` with `skillId`, `expectedRevision` set to that
     version, and the same `sourcePath`. It publishes the repo version and
     installs it for this agent.
   - For another agent: `openbot.install_local_skill` with `agentId`,
     `skillId`, and `revision`. Never copy files to that agent.
   - To remove an installed skill: `openbot.uninstall_skill`; never delete a
     skill folder under `.agents/skills/` or `.claude/skills/` by hand.
4. The source folder must be inside your agent workspace and OpenBot requires a
   workspace-relative `sourcePath`. If the checkout is outside the workspace,
   stop and report what is missing; do not copy the skill manually.
5. Report the returned skill id and revision. Do not install the skill for
   yourself again after `create_skill` or `revise_skill`.

## Refreshing an installed skill ("son sürümü al")

When the owner asks for the latest version of a skill without giving commands,
for example `dokploy skill son sürümü al` or `dokploy skillini güncelle`,
refresh that skill from this repository checkout yourself. After the owner
pulls changes into this repo, the same flow republishes them to the agent.

1. Open the checkout at `developer/openbot-generic-skills` inside your own
   workspace. If it is missing, clone it there from the `repo_url` in the host
   config or the repository URL the owner gave you. `refresh-guide` prints the
   configured path and URL, and suggests how to set `repo_url` with
   `python3 bootstrap.py setup --repo-url <url>` when it is missing.
2. Run `git status --short`. If the checkout is clean, run
   `git pull --ff-only`. If there are local changes or the pull cannot
   fast-forward, stop and report what blocks it; never discard uncommitted work
   or reset the checkout.
3. From the repository root run `python3 bootstrap.py` so the shared
   `openbot_skillkit` and repository state are updated on this host.
4. Run `python3 bootstrap.py refresh-guide <slug> --json` and follow the steps:
   `openbot.list_local_skills` to find the slug, then if it is present
   `openbot.read_local_skill` for `skillId` and `version`, then
   `openbot.revise_skill` with `expectedRevision=version` and the
   workspace-relative `sourcePath`. If the slug is absent, call
   `openbot.create_skill` with that `sourcePath` instead.
5. `revise_skill` and `create_skill` install the new revision for this agent
   only. If the owner also named another agent, call
   `openbot.install_local_skill` with `agentId`, `skillId` and the new
   `revision`. Never copy files.
6. Report the skill version and new revision. Never edit or copy files under
   `.agents/skills/` or `.claude/skills/` by hand.

Only a folder under `skills/<slug>/` is refreshed. For a skill name that is
not obvious from `catalog`, map it to the slug before running the guide.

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

- Follow `CONTRIBUTING.md` for shared-library-first rules (put shared or
  generic OpenBot/Git/security/host helpers in `lib/openbot_skillkit/` or
  `lib/openbot_skillkit/integrations/`, and keep all `skillkit_bootstrap.py`
  copies identical).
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
python3 bootstrap.py selftest
```

  That runs the library tests, every skill's offline selftest and the doctor
  gate. The individual commands also work: `python3 -m unittest discover -s
  tests -v`, `python3 skills/<slug>/scripts/skill.py selftest` and `python3
  bootstrap.py doctor`.

  `doctor` checks the repository itself for owner-specific or host-specific
  data. Add a positive (`expect  v`) and a negative (`expect  x`) sample to
  `tests/doctor.fixtures` whenever you add a new rule, and update
  `tests/test_doctor.py`.

- CI is manual-only so pushes stay fast. Run `gh workflow run ci.yml` (or use
  the Actions tab) for significant changes such as library, bootstrap, doctor,
  skill script, test or workflow edits, then check the result. The workflow
  runs `python bootstrap.py selftest` (library tests, every skill's selftest and
  the doctor gate) on Linux, Windows and macOS.
- New skills follow the common command contract in `README.md`, include
  `scripts/skillkit_bootstrap.py` so installed copies can find the shared
  library, and set an integer `order` in `SKILL.md` frontmatter for the
  recommended install order. The repository catalog discovers them
  automatically. Keep the order dependency-based: `dokploy-panel-access` 10,
  `dokploy-openbot-setup` 15, `hindsight-setup` 20, `hindsight-memory` 30,
  `hindsight-value-check` 40, `fleet-sync` 50, `comfyui-server-access` 60; never renumber alphabetically. Pyrefly diagnostics are disabled
  repository-wide by `pyrefly.toml`, so no per-skill search-path entries are
  needed.
