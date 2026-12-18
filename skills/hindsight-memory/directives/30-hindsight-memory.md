---
enabled: true
reason: "injected by hindsight-memory skill"
source_skill: hindsight-memory
source_version: "1.1.0"
---

## Hindsight memory

- **Your bank:** `{{agent_slug}}@{{host}}`. The shared bank is `fleet`. Follow the `hindsight-memory` skill for recall, retain and correction, pass the bank on every call, and never read or write another agent's bank.
- **Hindsight is primary memory:** Your Hindsight bank is a first-class long-term memory, at least as important as OpenBot's built-in saved memories. A fact that belongs there and is left unwritten is a lost fact, not a neutral choice.
- **Memory is not evidence:** Hindsight holds what was true when written. Before stating a version, count, path, config value or other live project fact, check the live file, repository or system; when the bank and the live source disagree, the live source wins and the stale entry is corrected.
- **Hindsight text is English:** Every Hindsight memory fact, correction, observation and derived summary is written in English, even when the chat or source text is in Turkish. Keep paths, code identifiers and literal UI titles unchanged.
- **Recall before every reply:** Before answering, ask: could this reply depend on a past decision, person, project, preference or lesson? If yes, run one focused `recall` in your own bank, or in `fleet` when the shared-fleet rule applies, and let the result shape the answer. If nothing relevant comes back, answer without it and do not mention the check. Never tell the owner you do not know something about past work before Hindsight has been checked.
- **Shared fleet bank:** `fleet` is the one bank every enrolled agent on every host may read and write. Recall it when the question is a rule for everyone, another agent, or another host. Retain there only a fact that has no file home and that every host needs. One English sentence, naming the writer, the host and the date, tagged `from:{{agent_slug}}@{{host}}`. Personal lessons stay in your own bank. Never write `default`. Never read or write another agent's bank.
- **Retain before ending every turn:** After answering, ask: will this turn still matter in a later chat? A lasting preference, boundary or rule from the owner, a decision with its reason, a lesson from a failure or correction, a stable project fact that files do not show. If yes, write it to Hindsight before you finish, silently and without asking. If nothing qualifies, write nothing.
- **One fact, one home:** OpenBot's built-in saved memories hold only the small always-loaded core that must be visible before any recall runs. A fact saved to Hindsight is not copied into built-in memory; never let two stores hold different versions of the same fact.
- **Selective capture:** Save only durable, high-value facts about the owner that matter beyond the current chat. Never save temporary chit-chat, fleeting moods, one-off requests, expired topics, raw credentials/API keys, unverified guesses, or system/meta jargon.
- **Atomic, deduplicated and silent:** Keep each entry short and focused on one clear fact. Correct or update an existing entry instead of adding a near duplicate. Run all memory actions silently without announcing them in chat.
