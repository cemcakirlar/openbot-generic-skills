---
name: hindsight-setup
order: 20
description: "Onboard an OpenBot host and selected agents to Hindsight: find and verify a reachable Hindsight endpoint, register the host MCP server, create each selected agent's bank, import the teammate template into new banks, install the memory skill, add the AGENTS.md bank line, and prove recall works. Use for first-time Hindsight enrollment or when an agent is missing Hindsight tools or its assigned bank."
---

# Hindsight setup

Outcome: the selected agents on one OpenBot host can use Hindsight through the
host MCP server, each with its own `<agent>@<host>` bank, the agent-side memory
skill enabled and a bank line in its `AGENTS.md`; every step is verified against
the live host and service.

## Runtime library

The installed skill folder contains `scripts/skill.py`,
`scripts/skillkit_bootstrap.py` and `references/`, not the repository's `lib/`
folder. The skill resolves `openbot_skillkit` from `OPENBOT_SKILLKIT_PATH`, then
a repository checkout's `lib/`, then the host shared install at
`<Shared>/openbot-skillkit/lib/`. Install or update this skill only through
OpenBot's local skill tools (`openbot.create_skill`, `openbot.revise_skill`,
`openbot.install_local_skill`) with the workspace-relative folder
`developer/openbot-generic-skills/skills/hindsight-setup`. Never copy the
folder into `.agents/skills/` or `.claude/skills/` by hand.

## When to use

- A host already runs OpenBot and named agents should start using Hindsight.
- An agent is missing the Hindsight tools or its assigned bank.
- Not for daily recall and retain behavior: that stays in the agent-side
  `hindsight-memory` skill assigned to each enrolled agent.
- Not for changing existing memories, clearing a bank or deleting a server.
- Not for measuring memory quality or cost: that is `hindsight-value-check`.

## Boundary

- This is operator setup. Run it only when the owner asks to enroll a host or
  named agents. Never enroll every agent on a host by default.
- Only the selected agents and their own files change. Leave shared directives,
  host-maintenance config and unselected agents untouched.
- Secrets never enter the repository, chat, logs or `AGENTS.md`. Resolve a key
  through the OpenBot Vault: call `openbot.list_api_keys` first, pass a Vault
  file path only in the environment of the single command that needs it, and
  call `openbot.request_api_key` when no saved key exists. Never ask for a key in
  plain chat.
- Changing an existing Hindsight server touches every host already connected to
  it. Get explicit owner approval before changing shared server settings or
  restarting it when other hosts depend on it.

## Find the endpoint and inputs

Do not assume Hindsight runs in Docker, on the same machine, or at a fixed
service name. Every installation differs: it may be a container sharing a Docker
network with this OpenBot host, a local process on a port, a service on another
machine with an internal DNS name, or an HTTPS endpoint with API auth. Ask the
owner for the address that actually works from the target host, and probe it
before changing anything.

Useful checks before setup:

```bash
python3 scripts/skill.py probe --url http://<hindsight-host>:8888
python3 scripts/skill.py probe --url https://<hindsight-domain> --api-key-env HINDSIGHT_API_KEY
```

`setup` saves the endpoint only after `/health` and the bank list answer:

```bash
python3 scripts/skill.py setup --url <base>
python3 scripts/skill.py setup --url <https-base> --api-key-env HINDSIGHT_API_KEY
```

- If the URL is unreachable, `setup` prints `ASK:` with exit `2` and asks for a
  reachable base URL; it does not guess another host or assume a network path.
- If the endpoint requires API auth, provide the key through the environment or
  OpenBot vault under `--api-key-env` (default `HINDSIGHT_API_KEY`); never write
  the key value to a file or message. A bank id is not a security boundary on
  its own; protect the endpoint with network isolation or HTTPS and auth.
- Record these inputs before changing anything:
  - **Host and agent names:** the target OpenBot host name and only the agents
    to enroll.
  - **Bank ids:** one per selected agent, `<agent>@<host>` in lowercase ASCII,
    with `@` allowed and `/` forbidden. Check the full list with the owner when
    names repeat across hosts.
  - **Hindsight base URL:** the address verified from inside the target host.
  - **Placement:** whether the target host and Hindsight share a machine or
    Docker network, or need an address routed between machines.
  - **Auth:** whether the API or MCP endpoint needs a Bearer token, and where the
    owner keeps it in the Vault.

Use `references/host-checklist.md` as the working checklist and evidence sheet.

## Procedure

1. **Verify the Hindsight server first.** Run `python3 scripts/skill.py probe
   --url <base>` (or `setup`) and confirm the health endpoint answers and the
   API lists banks. Keep its data in a persistent volume, set its LLM provider,
   model and key plus the UI access key in server-side environment settings, and
   never expose unauthenticated admin or MCP ports publicly. Set
   `HINDSIGHT_API_LLM_OUTPUT_LANGUAGE=English` in the server environment so
   retained facts, consolidated observations and reflected summaries are always
   English regardless of the source language; on current Hindsight releases
   this server setting overrides the built-in preserve-source-language rule,
   while a bank mission alone does not. When the server is missing, deploy it
   with persistent storage and those settings before continuing; stop here if
   the service is unhealthy.
2. **Make the network path work from the target host.** If OpenBot and
   Hindsight share one Docker machine, attaching Hindsight to the OpenBot host's
   Docker network is one option; if OpenBot runs natively, on another machine,
   or Hindsight is reachable another way, use an address that resolves and is
   reachable from the target host instead, with HTTPS and API auth when traffic
   leaves a trusted local network. Prove reachability from inside the target
   host by running `python3 scripts/skill.py probe --url <base>` there, not only
   from this workstation. If the target host stack is recreated with a new
   network name, re-check its address. Never expose an unauthenticated port to
   the public network to make the check pass.
3. **Register the host-level MCP server.** On the target OpenBot host add or
   update one HTTP MCP server named `hindsight` with URL `<base>/mcp/`. That
   multi-bank endpoint asks each call for `bank_id`; a single-bank URL
   `<base>/mcp/<bank-id>/` is only a convenience and is still available to the
   whole host, so it is not a security boundary. When the endpoint uses auth,
   add an `Authorization: Bearer <token>` header through the Vault-backed server
   setting, never in a file or message. Run the connection test and confirm the
   tool list includes `recall`, `reflect`, `retain`, `sync_retain`,
   `list_memories`, `update_memory` and `invalidate_memory`.
4. **Create only the missing banks and apply the teammate template to each new
   bank.** List existing banks with `python3 scripts/skill.py banks --json`. For
   each selected agent whose bank is absent, preview and create it with
   `python3 scripts/skill.py create-bank <bank-id> --name "<Agent name> @ <host>" --dry-run`,
   then run the same command without `--dry-run`. Never modify an existing bank.
   Then preview `python3 scripts/skill.py import-template <bank-id> --dry-run`
   and apply it without `--dry-run`. The import sets bank config, mental models
   and directives only; it does not delete or rewrite memories, and mental
   model content is generated asynchronously. Reuse an existing bank untouched;
   never clear, reset or overwrite one, and import the template into an
   existing bank only when the owner asks. The shared bank id is `fleet`.
   Enrollment does not create it and does not import the teammate template into
   it. Create `fleet` only when the owner asks and that id is missing. Leave an
   existing `fleet` untouched.
5. **Install the memory skill on selected agents only.** For each selected agent,
   read its setup first, then install the current `hindsight-memory` local skill
   revision from this repository's `skills/hindsight-memory` folder through
   OpenBot's local skill tools and make sure it is enabled. If it is already
   installed and enabled, confirm the revision; if its files were modified
   locally, stop and resolve that instead of overwriting them. Do not change
   unselected agents.
6. **Assign the bank in each selected agent's `AGENTS.md`.**
   - On fleet-managed hosts (`openbot-fleet`), run `fleet-sync sync-skills` and
     then `fleet-sync apply` (plus `verify`) so the bundled
     `directives/30-hindsight-memory.md` template from `hindsight-memory` is
     injected into `hosts/<host>/agents/<slug>/directives/50-skills/` with
     `<agent>@<host>` automatically (remove any duplicate hand-written
     `## Hindsight memory` block from `00-role.md` once applied).
   - On non-fleet hosts, add one `## Hindsight memory` section under that
     agent's role heading:

   ```markdown
   ## Hindsight memory

   - **Your bank:** `<bank-id>`. The shared bank is `fleet`. Follow the `hindsight-memory` skill for recall, retain and correction, pass the bank on every call, and never read or write another agent's bank.
   ```

   Make sure the line appears exactly once and names the same bank id created in
   step 4. Do not edit shared directives or host-management configuration. Verify
   with `python3 skills/hindsight-memory/scripts/skill.py verify --workspace <workspace>`
   from this checkout, or the installed skill's `verify` command.
7. **Verify from end to end.** Run `python3 scripts/skill.py status` and
   `python3 scripts/skill.py verify`, then complete every row in the verification
   table of `references/host-checklist.md`: server health, network reachability,
   MCP connection and tool list, bank list, each agent's installed skill and
   `AGENTS.md` line, and that unselected agents stayed unchanged. Run one live
   `sync_retain` plus `recall` round trip on one selected bank with a harmless
   test fact, then invalidate that test memory with a clear reason. Report the
   evidence without any secret or token.

## Commands

Run from the skill folder with `python3 scripts/skill.py <command>` (on Windows
use `python scripts/skill.py <command>`). Pass `--shared-root PATH` when the
host `Shared` folder is not discovered automatically. Exit codes: `0` ok or
ready, `1` error, `2` setup or answer needed, `3` verification mismatch.

| Command | Type | What it does |
| --- | --- | --- |
| `describe` | query | Print the skill signature, commands and expected MCP tool names as JSON. |
| `setup [--url URL] [--api-key-env NAME] [--shared-root PATH] [--dry-run] [--json]` | action | Probe the candidate URL and save `hindsight_url` and `api_key_env` only when health and bank list answer. Asks for a reachable URL when the probe fails. |
| `status [--shared-root PATH] [--json]` | query | Read-only health and bank list check against the configured endpoint. |
| `gate [--force] [--dry-run] [--shared-root PATH]` | decision | Deterministic routine gate; no network call. Wakes on missing config or changed config. |
| `probe [--url URL] [--api-key-env NAME] [--shared-root PATH] [--json]` | query | Test a Hindsight base URL: `/health` and bank list. Exit 0 healthy, 2 API key/auth needed, 1 unreachable. |
| `banks [--shared-root PATH] [--json]` | query | List existing Hindsight banks without changing them. |
| `create-bank BANK_ID [--name NAME] [--dry-run] [--shared-root PATH] [--json]` | action | Create one missing bank; an existing bank is left unchanged. `--dry-run` prints the plan. |
| `import-template BANK_ID [--file PATH] [--dry-run] [--shared-root PATH] [--json]` | action | Preview or apply the bundled teammate template to an existing bank. Run with `--dry-run` first. |
| `verify [--shared-root PATH] [--json]` | query | Re-check config, health and bank access. Exit 0 verified, 3 not verified. |
| `uninstall [--dry-run | --yes] [--shared-root PATH] [--json]` | action | Dry run lists only this skill's managed config folder; `--yes` removes only `<Shared>/openbot-config/skills/hindsight-setup/`. It does not delete Hindsight banks, the server or agent enrollments. |
| `selftest` | test | Run the offline end-to-end suite with a local fake Hindsight server. Exit 0 passed, 1 failed. |

## Failure paths

- **Health check fails:** stop before touching the host MCP record, banks or
  agents. Report the exact status or error and fix the server or URL first.
- **URL unreachable from the target host:** ask the owner for a base URL that is
  reachable from that host. Adjust the network path or use an authenticated
  HTTPS endpoint. Never guess Docker networking or expose an unauthenticated
  port publicly.
- **API auth required:** save the key in the OpenBot vault or inject it through
  the one command's environment under the configured `api_key_env` name. Do not
  retry a rejected key in a loop.
- **MCP test returns no tools or auth error:** check transport, URL and header
  source. Do not claim Hindsight is connected while the tool list is missing.
- **Skill install is blocked by modified files:** do not edit an installed copy;
  restore or update it through the normal skill publisher, then retry.
- **Existing bank conflicts or has data:** leave its records intact. Report the
  conflict and stop for that agent instead of deleting or reassigning the bank.
- **Shared server or another host would be interrupted:** stop and ask the owner
  before that change. Complete the independent agents first when they do not
  need it.

## Done means

A short report with a table per selected agent showing its bank id, skill state
and `AGENTS.md` result, plus the server health, network reachability probe, MCP
connection checks, and the result of the live retain and recall test. State
which agents were deliberately not changed and which endpoint was verified. No
secret appears in the report.
