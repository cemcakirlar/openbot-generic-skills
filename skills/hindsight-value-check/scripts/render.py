"""Markdown renderer for the Hindsight value report."""

from __future__ import annotations

import collections
from pathlib import Path
from typing import Any


def render(report: dict) -> str:
    lines = []
    lines.append("# Hindsight value report")
    lines.append("")
    if report.get("dry_run"):
        lines.append("**Dry run:** live golden recall probes and state writes were skipped.")
        planned = report.get("planned_golden_probes") or {}
        if planned:
            lines.append(
                f"Planned golden probes: {planned.get('question_count', 0)} question(s) "
                f"across {len(planned.get('banks') or [])} bank(s) "
                f"(`{Path(str(planned.get('golden_file') or '')).name}`)."
            )
        lines.append("")
    lines.append(f"Generated: {report['generated_at']} · token window: {report['period']} · runtime calls since: {report['since']}")
    lines.append("")
    lines.append("This report measures adoption, memory stock, token cost, and golden-question recall quality with a curated stale-claim audit. It does not prove outcome benefit: whether an agent used a memory to make a better decision still needs a baseline.")
    lines.append("")
    lines.append("## Scorecard")
    lines.append("")
    lines.append("| Agent | Bank | Facts | Source / derived | Docs | Mental models | Directives | Actual Hindsight calls | Tokens |")
    lines.append("|---|---|---:|---:|---:|---|---:|---:|---:|")
    total_facts = total_tokens = total_calls = 0
    for b in report["banks"]:
        call_counts = report["runtime_calls"].get(b["agent"], {})
        n_calls = sum(call_counts.values())
        mm = b["mental_models"]
        mm_text = f"{len(mm)} ({sum(1 for m in mm if m['chars'] > 0)} filled)" if mm else "0"
        lines.append(
            f"| {b['agent']} | `{b['bank_id']}` | {b['facts']} | {b['source_facts']} / {b['observations']} | {b['documents']} | {mm_text} | {b['directives']} | {n_calls} | {b['tokens']['total']:,} |"
        )
        total_facts += b["facts"]
        total_tokens += b["tokens"]["total"]
        total_calls += n_calls
    lines.append(f"| **Total** | {len(report['banks'])} banks | **{total_facts}** | | | | | **{total_calls}** | **{total_tokens:,}** |")
    lines.append("")
    lines.append("## Where the tokens went")
    lines.append("")
    lines.append("| Agent | LLM calls | Errors | Input | Output | Cached input | Refresh models | Retain | Consolidation | Recall (rerank) |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    agg: dict[str, int] = collections.Counter()
    for b in report["banks"]:
        ops = b["by_operation"]
        def op(name: str) -> int:
            return (ops.get(name) or {}).get("tokens", 0)
        refresh = op("refresh_mental_model") + op("dry_run_refresh_mental_model")
        retain = op("retain")
        cons = op("consolidation")
        recall = op("recall") + op("reflect")
        lines.append(
            f"| {b['agent']} | {b['llm_calls']} | {b['llm_errors']} | {b['tokens']['input']:,} | {b['tokens']['output']:,} | {b['tokens']['cached']:,} | {refresh:,} | {retain:,} | {cons:,} | {recall:,} |"
        )
        agg["calls"] += b["llm_calls"]; agg["errors"] += b["llm_errors"]
        agg["refresh"] += refresh; agg["retain"] += retain; agg["cons"] += cons; agg["recall"] += recall
        agg["input"] += b["tokens"]["input"]; agg["output"] += b["tokens"]["output"]; agg["cached"] += b["tokens"]["cached"]; agg["total"] += b["tokens"]["total"]; agg["thoughts"] += b["tokens"]["thoughts"]
    lines.append(
        f"| **Total** | **{agg['calls']}** | **{agg['errors']}** | **{agg['input']:,}** | **{agg['output']:,}** | **{agg['cached']:,}** | **{agg['refresh']:,}** | **{agg['retain']:,}** | **{agg['cons']:,}** | **{agg['recall']:,}** |"
    )
    lines.append("")
    if report.get("golden_probes_excluded"):
        lines.append(f"Excluded {report['golden_probes_excluded']} zero-token recall calls counted by Hindsight from this report's golden probes.")
        lines.append("")
    operation_total = agg["refresh"] + agg["retain"] + agg["cons"]
    if operation_total:
        lines.append(
            f"Share of operation-traced tokens: refresh models {agg['refresh']/operation_total*100:.1f}%, retain {agg['retain']/operation_total*100:.1f}%, consolidation {agg['cons']/operation_total*100:.1f}%. Operation traces include reasoning tokens ({agg['thoughts']:,} across active banks) and do not add up exactly to total tokens."
        )
        lines.append("")
    lines.append("## Actual agent tool calls")
    lines.append("")
    lines.append("Counted from local provider session logs (OpenCode execute code and Grok MCP tool updates), deduplicated by tool call id where available. Admin and setup calls are included.")
    lines.append("")
    lines.append("| Agent | Total | Read / lookup | Write / correct | Method breakdown |")
    lines.append("|---|---:|---:|---:|---|")
    for agent in sorted(report["runtime_calls"]):
        counts = report["runtime_calls"][agent]
        reads = sum(v for k, v in counts.items() if k in READ_METHODS)
        writes = sum(v for k, v in counts.items() if k in WRITE_METHODS)
        breakdown = ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"| {agent} | {sum(counts.values())} | {reads} | {writes} | {breakdown} |")
    lines.append("")
    quality = report.get("quality")
    if quality:
        golden = quality.get("golden") or {}
        summary = golden.get("summary") or {}
        runtime = quality.get("runtime_audit") or {}
        golden_name = Path(quality.get("golden_file") or "hindsight-golden-questions.json").name
        lines.append("## Recall quality (golden questions)")
        lines.append("")
        lines.append(f"Fixed set: `{golden_name}` (the host's curated golden question file). Retrieval questions have an answer already in the bank; freshness questions expect a current live fact. Each query is sent to Hindsight recall; a hit is the expected answer appearing in the top 5. A stale hit is a known superseded claim in the top 5. Golden probes are read-only recall requests costing 0 LLM tokens; the cost table above was read before this run's probes.")
        lines.append("")
        lines.append("| Agent | Retrieval hits @5 | Freshness passed | All hits @5 | Questions with stale claim in top 5 | Stale claim occurrences | Stored stale facts still valid |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for bank_id, bank in golden.get("banks", {}).items():
            agent = next((b["agent"] for b in report["banks"] if b["bank_id"] == bank_id), bank_id)
            retrieval = f"{bank['retrieval_hits']}/{bank['retrieval_total']}"
            rate = bank.get("retrieval_hit_rate")
            if rate is not None:
                retrieval += f" ({rate*100:.1f}%)"
            freshness = f"{bank['freshness_passed']}/{bank['freshness_total']}"
            lines.append(
                f"| {agent} | {retrieval} | {freshness} | {bank['hits']}/{bank['total']} | {bank['stale_questions']}/{bank['total']} | {bank['stale_occurrences']} | {bank['stored_stale_facts']} |"
            )
        retrieval_rate = summary.get("retrieval_hit_rate")
        retrieval_text = f"{summary.get('retrieval_hits', 0)}/{summary.get('retrieval_total', 0)}"
        if retrieval_rate is not None:
            retrieval_text += f" ({retrieval_rate*100:.1f}%)"
        lines.append(
            f"| **Total** | **{retrieval_text}** | **{summary.get('freshness_passed', 0)}/{summary.get('freshness_total', 0)}** | **{summary.get('hits', 0)}/{summary.get('questions', 0)}** | **{summary.get('stale_questions', 0)}/{summary.get('questions', 0)}** | **{summary.get('stale_occurrences', 0)}** | **{summary.get('stored_stale_facts', 0)}** |"
        )
        lines.append("")
        lines.append("Per-question result (top 5, budget `" + str(golden.get("config", {}).get("budget", "low")) + "`):")
        lines.append("")
        lines.append("| ID | Agent | Kind | Query | Hit @5 | Rank | Stale in top 5 |")
        lines.append("|---|---|---|---|---:|---:|---|")
        for bank_id, bank in golden.get("banks", {}).items():
            agent = next((b["agent"] for b in report["banks"] if b["bank_id"] == bank_id), bank_id)
            for q in bank["questions"]:
                stale_ids = ", ".join(sorted({hit["claim_id"] for hit in q["stale_hits"]})) or "-"
                lines.append(
                    f"| {q['id']} | {agent} | {q['kind']} | {q['query']} | {'yes' if q['hit'] else 'no'} | {q['hit_rank'] or '-'} | {stale_ids} |"
                )
        lines.append("")
        flagged = []
        for bank_id, bank in golden.get("banks", {}).items():
            agent = next((b["agent"] for b in report["banks"] if b["bank_id"] == bank_id), bank_id)
            for q in bank["questions"]:
                if not q["hit"] or q["stale_hits"]:
                    flagged.append((agent, q))
        if flagged:
            lines.append("Questions that missed or surfaced a stale claim:")
            lines.append("")
            for agent, q in flagged:
                if q["hit"]:
                    outcome = f"hit at rank {q['hit_rank']}"
                else:
                    outcome = "miss"
                lines.append(f"- **{q['id']} ({agent}, {q['kind']}, {outcome})**: {q['query']} Expected: {q['expected']}.")
                for hit in q["stale_hits"]:
                    lines.append(f"  - stale {hit['claim_id']} at rank {hit['rank']} (`{str(hit['fact_id'])[:8]}`): {hit['description']} - {hit['text']}")
                if not q["hit"] and q["top_results"]:
                    top = q["top_results"][0]
                    lines.append(f"  - top result (`{str(top.get('id'))[:8]}`): {top.get('text')}")
            lines.append("")
        else:
            lines.append("No golden question missed or surfaced a known stale claim.")
            lines.append("")
        lines.append("### Runtime recall audit")
        lines.append("")
        lines.append(
            f"Audited {runtime.get('calls_audited', 0)} actual agent recall calls since {runtime.get('since')}; {runtime.get('calls_with_results', 0)} produced parseable top-5 results. A stale-memory error is a call whose top 5 contains a known superseded claim whose `stale_since` time is at or before the call time."
        )
        lines.append("")
        lines.append("| Agent | Recall calls audited | With parseable results | Stale-memory error calls | Stale claim occurrences |")
        lines.append("|---|---:|---:|---:|---:|")
        for agent, stats in (runtime.get("by_agent") or {}).items():
            lines.append(f"| {agent} | {stats['calls']} | {stats['calls_with_results']} | {stats['stale_calls']} | {stats['stale_claim_hits']} |")
        lines.append(
            f"| **Total** | **{runtime.get('calls_audited', 0)}** | **{runtime.get('calls_with_results', 0)}** | **{runtime.get('stale_calls', 0)}** | **{runtime.get('stale_claim_hits', 0)}** |"
        )
        lines.append("")
        if runtime.get("details"):
            lines.append("Stale-memory errors in actual recalls:")
            lines.append("")
            for detail in runtime["details"]:
                lines.append(f"- **{detail['time']} {detail['agent']}**: query `{detail['query']}`")
                for hit in detail["stale_matches"]:
                    lines.append(
                        f"  - {hit['claim_id']} at rank {hit['rank']} (`{str(hit['fact_id'])[:8]}`): {hit['description']} - {hit['text']}"
                    )
            lines.append("")
        else:
            lines.append("No actual recall call returned a known stale claim in its top 5.")
            lines.append("")
        lines.append(f"Stale-claim inventory is curated in `{golden_name}`, not inferred automatically. Stored stale facts and runtime matches use the same inventory; counts are a lower bound on stale information in the banks.")
        lines.append("")
    lines.append("## Mental models and bank health")
    lines.append("")
    for b in report["banks"]:
        if b["facts"] == 0 and not b["mental_models"]:
            continue
        mm = "; ".join(f"{m['name']}: {m['chars']:,} chars, stale={m['is_stale']}, refreshed={m['last_refreshed_at']}" for m in b["mental_models"])
        ops = b["operations"]
        lines.append(f"- **{b['agent']}**: {mm or 'no mental models'}. Operations: {ops}; failed ops: {b['failed_operations']}; failed consolidation: {b['failed_consolidation']}.")
    lines.append("")
    lines.append("## What this does not measure")
    lines.append("")
    lines.append("- Whether an agent actually used a recalled fact in its reply, or made a better decision because of it.")
    lines.append("- Whether Hindsight saved the owner time, avoided a repeated question, or prevented a repeated mistake compared with a no-Hindsight baseline.")
    lines.append("- Whether stored memories are correct beyond the curated stale-claim inventory. Retrieval hit@5 shows the expected answer was available and ranked; it does not prove an agent relied on it correctly.")
    lines.append("")
    lines.append("For outcome benefit, compare the same tasks with recall enabled and disabled on a copy, and track owner corrections and repeated questions per week alongside the golden score.")
    lines.append("")
    return "\n".join(lines)


