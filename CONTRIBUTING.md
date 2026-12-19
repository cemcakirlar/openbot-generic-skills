# Contributing to openbot-generic-skills

Thank you for contributing to `openbot-generic-skills`. Every skill in this
repository is a standalone, deterministic, cross-platform Python capability set
built on the shared `openbot_skillkit` library.

## 1. Shared library first (no duplication)

Before adding a helper inside a skill script, check whether it already exists
in `lib/openbot_skillkit/` or `lib/openbot_skillkit/integrations/`:

- **Core modules (`lib/openbot_skillkit/`)**:
  - `paths.py`: shared config tree, skill folders, host/server detection,
    `slugify`, OS/runtime helpers, OpenBot config and agents root probes.
  - `files.py`: atomic UTF-8 writes, guarded chmod, safe `rmtree`.
  - `console.py`: CLI parser, exit codes, ASCII-safe JSON output,
    `add_shared_args`, `emit_shared_root_ask`.
  - `config.py`: read/save skill config and ownership manifest.
  - `env.py`: environment and OpenBot vault key lookup.
  - `setup.py`: common `setup` protocol.
  - `gates.py`: deterministic decision gates and state.
  - `scratch.py`: per-skill scratch folders and CLI.
  - `net.py`: stdlib HTTP/JSON client with redirect refusal.
  - `sqlite_ro.py`: read-only SQLite through `Path.as_uri()`.
  - `security.py`: secret pattern detection and line/PEM redaction.
  - `git_ops.py`: safe fast-forward pulls, staged-index checks, and scoped commits.
  - `directives.py`: optional frontmatter parsing, strict template rendering,
    alphabetical fragment traversal, and `.openbot/skills-lock.json` inspection.
  - `uninstall.py`: safe per-skill data folder removal.
  - `audit.py`: secret-redacted, rotating JSONL command audit log.
  - `install.py`: install/status for the host shared copy.
- **External service clients (`lib/openbot_skillkit/integrations/`)**:
  - `dokploy.py`: Dokploy API client and `api_from_config`.
  - `hindsight.py`: Hindsight API and bank helpers.
  - `openbot.py`: OpenBot loopback Local Scripts API client and read-only
    `projection_agents` helpers.
  - `comfyui.py`: ComfyUI HTTP and RFC 6455 WebSocket client built on
    `net.open_url`.

Rules for reuse:

1. **Extract shared logic immediately:** If a helper is needed by two or more
   skills, or wraps a generic OpenBot, Git, security, or host concern, place it
   in `lib/openbot_skillkit/` (or `lib/openbot_skillkit/integrations/` for an
   external service) instead of copying it into a skill.
2. **Keep skills focused:** Each `skills/<slug>/scripts/` directory should hold
   only that skill's own CLI wiring and domain logic.
3. **Keep `skillkit_bootstrap.py` identical:** Every skill ships a copy at
   `skills/<slug>/scripts/skillkit_bootstrap.py` because OpenBot installs only
   the skill folder. All copies must remain byte-for-byte identical (enforced by
   `tests/test_skillkit.py`).
4. **No compatibility shims:** Update callers directly when refactoring or
   moving helpers. Do not leave re-export wrappers, aliases, or `@deprecated`
   stubs behind.
5. **Version bumps:** Bump `lib/openbot_skillkit/__init__.py` `__version__`
   when adding shared helpers (and `SKILLKIT_API` only on breaking contract
   changes). Bump the affected skill's `scripts/skill.py` `VERSION` when its
   behavior changes.

## 2. Skill contract

Every skill under `skills/<slug>/` must be independently installable and expose
one entry point at `skills/<slug>/scripts/skill.py` implementing:

| Command | Purpose |
| --- | --- |
| `describe` | JSON signature: name, version, commands, config and secret contract. |
| `setup` | Validate inputs, save config and manifest, report readiness; idempotent; supports `--dry-run`. |
| `status` | Read-only readiness check, including a live read-only call where applicable. |
| `gate` | Deterministic routine decision; last line `{"wakeAgent": bool, "reason": "..."}`; `--dry-run` writes no state. |
| capability commands | Query or action commands; every action supports `--dry-run`. |
| `verify` | Re-read the result or connection; `0` verified, `3` mismatch. |
| `uninstall` | Dry run lists the skill's data folder; `--yes` removes only that folder. |
| `selftest` | Offline end-to-end test using temporary paths and fake servers/keys. |

Exit codes: `0` ok/ready, `1` error, `2` setup or answer needed (`ASK:`),
`3` verification mismatch or drift.

Set an integer `order` in `SKILL.md` frontmatter reflecting real dependency
order (setup before dependent behavior skills), never alphabetical order.
Keep every prerequisite explicit and deterministic: if another skill or config
is absent, report it cleanly and exit `2` instead of crashing.

## 3. Optional skill-injected `directives/`

A skill may bundle Markdown directive fragments under
`skills/<slug>/directives/*.md` for `fleet-sync sync-skills` to mirror into
`hosts/<host>/agents/<slug>/directives/50-skills/`:

- Files are traversed in plain **alphabetical order** (soft convention:
  zero-padded two-digit prefixes with gaps such as `10-`, `20-`, `30-`).
- YAML frontmatter is optional. When present, `enabled` is required; `reason`
  and custom metadata keys are optional.
- Only whitelisted template placeholders are allowed: `{{agent_slug}}`,
  `{{agent_name}}`, `{{agent_id}}`, and `{{host}}`.
- Include only rules specific to the skill (delta rules) so installed agents do
  not get duplicate noise alongside OpenBot's built-in prompt or fleet
  directives.

## 4. Portability, security, and verification

- **Stdlib only:** Zero third-party dependencies in `lib/openbot_skillkit/` or
  skill scripts. Must run on Linux, macOS, and Windows.
- **No host or personal data:** Never commit real repository URLs, emails,
  absolute host paths, tokens, private addresses, or OpenBot agent IDs. Use
  placeholders like `<repo-url>`, `<Shared>`, `example.test`, and `127.0.0.1`.
  `doctor.py` enforces this.
- **Doctor rules:** Whenever adding a new rule to `doctor.py`, add matching
  positive (`expect  v`) and negative (`expect  x`) samples to
  `tests/doctor.fixtures` and update `tests/test_doctor.py`.
- **Changelog:** Record notable changes under `[Unreleased]` in `CHANGELOG.md`
  without creating git tags or GitHub releases unless asked.
- **Tests:** Add library unit tests in `tests/test_skillkit.py` and skill
  offline tests in `skills/<slug>/scripts/` (`selftest`). Run the full offline
  gate before pushing:

```bash
python3 bootstrap.py selftest
```

That runs the unit test suite, every skill's offline selftest, and
`python3 bootstrap.py doctor`. For significant changes (library, bootstrap,
doctor, skill scripts, tests, or CI), you can also trigger the cross-platform
workflow manually via `gh workflow run ci.yml`.
