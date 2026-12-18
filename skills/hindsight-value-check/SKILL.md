---
name: hindsight-value-check
order: 40
description: "Run the fixed Hindsight memory quality, cost and stale-fact audit: golden retrieval questions, freshness traps, curated stale-claim scan, runtime recall audit, mental-model health and token usage. Use when the owner asks to measure Hindsight value or quality, or when a routine needs a repeatable Hindsight check."
---

# Hindsight value check

Outcome: a deterministic report on whether Hindsight memory is being used,
what it costs, whether it retrieves the right facts, and whether known stale
claims still surface. The report is evidence for a decision, not a verdict on
whether memory improved an agent's judgement.

## Runtime library

The installed skill folder contains `scripts/` and `config.example.json`, not
the repository's `lib/` folder. The skill resolves `openbot_skillkit` from
`OPENBOT_SKILLKIT_PATH`, then a repository checkout's `lib/`, then the host
shared install at `<Shared>/openbot-skillkit/lib/`. Install or update this skill
only through OpenBot's local skill tools (`openbot.create_skill`,
`openbot.revise_skill`, `openbot.install_local_skill`) with the workspace-relative
folder `developer/openbot-generic-skills/skills/hindsight-value-check`. Never
copy the folder into `.agents/skills/` or `.claude/skills/` by hand.

## When to use

- The owner asks how Hindsight memory is performing, what it costs, whether
  old facts still leak, or whether a change improved quality.
- A current snapshot is needed before deciding whether to change bank settings,
  clean memories or refresh mental models.
- Not for daily recall, retaining facts or correcting memories: that is
  `hindsight-memory`. Not for first-time setup or network onboarding: that is
  `hindsight-setup`.
- This audit is read-only against Hindsight. It never updates, invalidates or
  retains memories and never triggers consolidation or refresh. If it finds a
  stale fact, fix that only on a separate owner request.

## Commands

Run from the skill folder with `python3 scripts/skill.py <command>` (on Windows
use `python scripts/skill.py <command>`). Exit codes: `0` ok or ready, `1`
error or failed check, `2` setup or answer needed, `3` verification mismatch.

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print the skill signature, commands, config keys and library source as JSON. |
| `setup [--url URL] [--api-key-env NAME] [--host-record PATH] [--shared-root PATH] [--dry-run] [--json]` | action | Probe Hindsight, save config, find the host record, create or extend the golden question file and write the manifest. |
| `status [--shared-root PATH] [--json]` | query | Read-only check of config, Hindsight health/banks and golden questions. |
| `gate [--force] [--dry-run] [--shared-root PATH]` | decision | Deterministic routine gate; no network call. Wakes on missing config, ambiguous key or changed config/golden file. |
| `report [--since 7d] [--period 7d] [--skip-golden] [--dry-run] [--json] [--golden PATH] [--state PATH] [--shared-root PATH]` | query | Run the audit and print a Markdown report or JSON (`--dry-run` skips live golden recall probes and state writes). |
| `verify [--shared-root PATH] [--json]` | query | Re-check config, Hindsight health/banks and golden questions. Exit 0 verified, 3 not verified. |
| `uninstall [--dry-run | --yes] [--shared-root PATH] [--json]` | action | Dry run lists only `<Shared>/openbot-config/skills/hindsight-value-check/`; `--yes` removes only that folder. It does not touch Hindsight or bank data. |
| `selftest` | test | Run the offline end-to-end suite with a local fake Hindsight server. Exit 0 passed, 1 failed. |

## Setup

Run once per host, after cloning and bootstrapping the repository. The Hindsight
base URL is asked for or probed, never assumed from a fixed network layout:

```bash
python3 scripts/skill.py setup --url <Hindsight base URL>
python3 scripts/skill.py setup --url <https-base> --api-key-env HINDSIGHT_API_KEY
python3 scripts/skill.py setup --shared-root <Shared path>
```

`setup` takes the candidate base URL from `--url`, then `HINDSIGHT_BASE_URL` /
`HINDSIGHT_URL` in the environment, then existing config, then the local service
default `http://hindsight:8888`. It normalises the address (single-label service
names such as Docker service names are allowed, as are ordinary hostnames and
HTTPS endpoints), checks `/health`, reads the bank list, records `host_record`
when `--host-record PATH` is given or exactly one host record in
`<Shared>/openbot-hosts/hosts/*/host.json` names the same OpenBot folder, saves
the config, notes which local session sources are present, creates the golden
question file with one empty entry per bank, and writes the ownership manifest.
When the server cannot be reached it prints one `ASK:` line and exits `2`; ask
the owner for a URL reachable from this host, then run `setup --url <URL>`
again. Do not guess Docker networking or another host's address.

Hindsight may require API auth. `api_key_env` names an optional environment or
OpenBot Vault key (default `HINDSIGHT_API_KEY`); if the endpoint answers 401/403
and no key is present, setup asks for the key through the Vault or environment.
The key value is never written to config or printed. `HINDSIGHT_BASE_URL` and
`HINDSIGHT_URL` override the URL for one command without changing config.

When `host_record` is set and its `paths.openbot_config` is present, the report
reads `openbot.db` from that folder; `OPENBOT_CONFIG_DIR` overrides it for one
run and `OPENBOT_DB` names the file directly. With no record it keeps the
configured `openbot_db` path. It also adds any new bank to an existing golden
file without touching existing questions or claims.

Everything lives under `<Shared>/openbot-config/skills/hindsight-value-check/`:
`config.json` (`hindsight_url`, `api_key_env`, `host_record`, `openbot_db`,
`opencode_db`, `grok_sessions`), `golden-questions.json` (the host's curated
questions), `state/golden-probes.json` (probe counter), `temp/` and
`manifest.json`. None of it is inside the skill folder, so an update never
erases it. Exit 0 configured, 2 an answer is needed, 1 error or bad usage.

`config.example.json` lists the defaults. Never copy it over an existing host
config or put secrets in it.

## First run: create the golden questions

Setup leaves every bank with an empty question list. The script measures only
what the golden file asks, so draft the first set before the first full run:

1. **Read live memories.** For each active bank, list current memories through
   `GET <hindsight-url>/v1/default/banks/<bank-id>/memories/list` or the
   Hindsight tools when this agent has them. Choose durable facts, decisions
   and lessons that a future answer should retrieve.
2. **Write retrieval questions.** Give each bank 8 to 10 `retrieval` entries
   with `id`, `kind`, `query`, a short `expected` answer, `match_any` (a list of
   case-insensitive regex fragments that appear in the stored fact text) and
   `expected_fact_ids` (the stored memory ids). Match against the real stored
   text, not paraphrase, and keep the patterns narrow enough that unrelated
   results do not match.
3. **Add freshness questions.** One `freshness` entry per bank asks for a live
   value that changes, such as a current version, count or setting, with the
   answer verified against its live source today and the same matching fields.
4. **List known stale claims.** For each superseded fact the owner already
   knows, add a `stale_claims` entry: `id`, `description`, regex `pattern` that
   matches the old claim text, `truth` naming the live value that replaced it,
   and `stale_since` as a UTC timestamp from which the old claim is false. Only
   add a claim verified against a live source; the list is a curated lower
   bound, not an automatic scan.
5. **Run the full check once.** Confirm the summary counts match the number of
   banks and questions. The counts are now the host's baseline.

Example of one question entry:

```json
{
  "id": "A1",
  "kind": "retrieval",
  "query": "What does the release rule say about version tags?",
  "expected": "Versions live in the changelog; no git tag or release is created.",
  "match_any": ["versions live in the changelog", "no git tag or release"],
  "expected_fact_ids": ["<memory-id>"]
}
```

Change questions or claims only when the owner asks, a new bank starts using
Hindsight, or a live fact changed. The golden file stays on its host and is
never copied into this skill folder.

## Run

Run from a workspace root; the script resolves its config and golden file from
the shared tree, so its location relative to the workspace does not matter.

Quick cost-only snapshot, a few seconds:

```bash
python3 <skill-dir>/scripts/skill.py report \
  --since 7d --period 7d --skip-golden
```

Full quality run, about two minutes for 20 questions:

```bash
python3 <skill-dir>/scripts/skill.py report \
  --since 7d --period 7d \
  > reports/hindsight-value.md
```

Machine-readable output:

```bash
python3 <skill-dir>/scripts/skill.py report \
  --since 7d --period 7d --json \
  > reports/hindsight-value.json
```

`--golden PATH` reads another question file, `--state PATH` overrides the
probe counter, and `--since` sets the runtime log window (`7d`, `24h` or an ISO
UTC time). Exit codes: `0` a report was produced; `2` setup, API key or golden
questions are missing, with the next command printed; `1` the Hindsight API or a
session source failed, the golden file was invalid, or an argument was bad.
Report the actual error; do not claim the measurement ran.

## What it reads and writes

- Hindsight HTTP API at the configured `hindsight_url`: bank stats, LLM token
  stats, mental models, directives, memory lists and recall queries.
- OpenBot's read-only SQLite store to map sessions and agents to names.
- Local OpenCode and Grok session logs to count real agent Hindsight calls and
  audit the top results of actual recalls.
- The host golden question file and `state/golden-probes.json` beside the
  config. Nothing is written into Hindsight or the skill folder.

Golden recall probes cost 0 LLM tokens, but Hindsight counts each recall call.
The script records the before and after call counts around the golden run and
subtracts those probes from later cost reports, so repeated runs do not inflate
Hindsight usage.

## How to read the report

- **Retrieval hits @5:** the expected stored answer appears in the top five.
  High hit rate means the fact is retrievable, not that an agent used it well.
- **Freshness questions:** a miss means the bank lacks the current live fact and
  needs correction or a fresh retain.
- **Stored stale facts still valid:** target is `0` for the curated inventory.
  Any hit needs a live-source check and a separate cleanup approval.
- **Runtime recall audit:** actual recall calls remain in the report even after
  cleanup, because those past calls really returned stale results.
- **Mental models:** check `stale`, content size and last refresh time. A stale
  flag usually clears after the next refresh.
- **Tokens:** operation traces include reasoning tokens and may not add exactly
  to total tokens. Golden probes themselves add no Hindsight LLM tokens.
- **Outcome benefit is not measured:** a retrieval hit does not prove an agent
  relied on the fact or made a better decision. Compare the same tasks with
  recall enabled and disabled, and track owner corrections and repeated
  questions per week alongside the golden score.

## Failure paths

- No config or missing `hindsight_url`: print `python3 scripts/skill.py setup`
  and exit `2`, never guess a server address or path.
- Hindsight unreachable, auth rejected or a session source unreadable: exit `1`
  with the real error; the partial report is not printed.
- Golden file missing or invalid: setup run creates a valid empty file; for a
  full run with no questions, exit `2` and name the file and the first-run step.
- A stale claim or freshness miss is a finding, not a crash: report it and do
  not change the bank without a separate owner request.

## Done means

The command exited `0` and a non-empty report or valid JSON was written. In a
full run the summary names the expected number of banks and questions, the
golden file and the excluded probe count when applicable. If a run changed
nothing in Hindsight, say so plainly; if a finding needs a cleanup, state what
changed and attach the report.
