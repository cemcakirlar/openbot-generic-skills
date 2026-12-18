"""Read-only Hindsight audit collection, golden evaluation and runtime log audit.

All network access goes through the shared Hindsight integration client; all
SQLite access is read-only through openbot_skillkit.sqlite_ro. Nothing here
writes to Hindsight or changes bank data.
"""

from __future__ import annotations

import collections
import datetime as dt
import glob
import json
import os
import re
from pathlib import Path

from openbot_skillkit import files, sqlite_ro
from openbot_skillkit.integrations import openbot as openbot_api
from openbot_skillkit.integrations.hindsight import Api


def parse_since(value: str) -> dt.datetime:
    m = re.fullmatch(r"(\d+)([hd])", value)
    if m:
        now = dt.datetime.now(dt.timezone.utc)
        return now - dt.timedelta(hours=int(m.group(1))) if m.group(2) == "h" else now - dt.timedelta(days=int(m.group(1)))
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def parse_utc(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def agent_names_and_sessions(openbot_db: str) -> tuple[dict[str, str], dict[str, str]]:
    conn = sqlite_ro.connect_ro(openbot_db)
    try:
        db_agents = openbot_api.read_db_agents_from_conn(conn)
        names = {agent_id: str(doc.get("name") or agent_id) for agent_id, doc in db_agents.items()}
        sessions: dict[str, str] = {}
        for external_id, thread_id in conn.execute(
            "select external_session_id, thread_id from projection_provider_sessions"
        ):
            m = re.match(r"openbot-thread-(agent-[0-9a-f-]{36})", thread_id or "")
            if m and external_id:
                sessions[external_id] = names.get(m.group(1), m.group(1))
    finally:
        conn.close()
    return names, sessions


def opencode_sessions(opencode_db: str, names: dict[str, str]) -> dict[str, str]:
    if not os.path.exists(opencode_db):
        return {}
    conn = sqlite_ro.connect_ro(opencode_db)
    result = {}
    for sid, directory in conn.execute("select id, directory from session_v2"):
        if directory:
            agent_id = directory.rstrip("/").split("/")[-1]
            result[sid] = names.get(agent_id, agent_id)
    conn.close()
    return result


def runtime_calls(since: dt.datetime, names: dict[str, str], sessions: dict[str, str], opencode_db: str, grok_sessions: str):
    calls: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    sources = {"opencode": 0, "grok": 0}
    since_ms = int(since.timestamp() * 1000)
    # OpenCode: Hindsight MCP calls appear inside execute tool code.
    if os.path.exists(opencode_db):
        conn = sqlite_ro.connect_ro(opencode_db)
        dir_to_agent = opencode_sessions(opencode_db, names)
        pat = re.compile(r"tools\.hindsight\.(\w+)\s*\(")
        for sid, data in conn.execute(
            "select session_id, data from session_part where type='tool' and time_created>=?", (since_ms,)
        ):
            try:
                part = json.loads(data)
            except Exception:
                continue
            if part.get("name") != "execute":
                continue
            code = (part.get("state") or {}).get("input", {}).get("code", "")
            found = pat.findall(code)
            if not found:
                continue
            agent = dir_to_agent.get(sid, "unknown")
            sources["opencode"] += len(found)
            for method in found:
                calls[agent][method] += 1
        conn.close()
    # Grok: completed MCP tool updates with server_name hindsight.
    seen = set()
    for path in glob.glob(os.path.join(grok_sessions, "*", "*", "updates.jsonl")):
        sid = os.path.basename(os.path.dirname(path))
        agent = sessions.get(sid)
        if not agent:
            continue
        if os.path.getmtime(path) < since.timestamp():
            continue
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            if '"MCP"' not in line:
                continue
            try:
                event = json.loads(line)
            except Exception:
                continue
            update = event.get("params", {}).get("update", {})
            if update.get("sessionUpdate") != "tool_call_update":
                continue
            out = update.get("rawOutput") or {}
            if out.get("type") != "MCP" or out.get("server_name") != "hindsight":
                continue
            key = (sid, update.get("toolCallId"))
            if key in seen:
                continue
            seen.add(key)
            calls[agent][out.get("tool_name") or "unknown"] += 1
            sources["grok"] += 1
    return calls, sources


def collect(api: Api, openbot_db: str, opencode_db: str, grok_sessions: str, since: dt.datetime, period: str, probe_entries: list[dict] | None = None) -> dict:
    banks = api.list_banks()
    names, sessions = agent_names_and_sessions(openbot_db)
    prefix_to_name = {name.lower(): name for name in set(names.values())}
    report = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "period": period, "banks": []}
    for bank in sorted(banks, key=lambda b: b["bank_id"]):
        bid = bank["bank_id"]
        prefix = bid.split("@")[0]
        stats = api.bank_stats(bid)
        llm = api.llm_stats(bid, period=period, split_by="operation")
        models_raw = api.mental_models(bid)
        models = []
        model_items = models_raw.get("items", []) if isinstance(models_raw, dict) else (models_raw if isinstance(models_raw, list) else [])
        for item in model_items:
            mid = item.get("id")
            try:
                detail = api.mental_model(bid, str(mid))
            except Exception:
                detail = item
            models.append({
                "id": mid,
                "name": detail.get("name"),
                "chars": len(detail.get("content") or ""),
                "is_stale": bool(detail.get("is_stale")),
                "last_refreshed_at": detail.get("last_refreshed_at"),
            })
        directives = api.directives(bid)
        dir_items = directives.get("directives") or directives.get("items") or [] if isinstance(directives, dict) else directives
        tokens = {"input": 0, "output": 0, "cached": 0, "thoughts": 0, "total": 0}
        calls = 0
        errors = 0
        series: dict[str, dict] = {}
        for bucket in llm.get("buckets", []):
            for key, value in (bucket.get("tokens") or {}).items():
                tokens[key] = tokens.get(key, 0) + value
            calls += bucket.get("total", 0)
            errors += (bucket.get("statuses") or {}).get("error", 0)
            for op, sv in (bucket.get("series") or {}).items():
                row = series.setdefault(op, {"calls": 0, "tokens": 0, "errors": 0, "duration_ms": 0})
                for key in row:
                    row[key] += sv.get(key, 0)
        by_type = stats.get("nodes_by_fact_type") or {}
        source_facts = by_type.get("world", 0) + by_type.get("experience", 0)
        report["banks"].append({
            "bank_id": bid,
            "agent": prefix_to_name.get(prefix, prefix),
            "facts": stats.get("total_nodes", 0),
            "source_facts": source_facts,
            "observations": by_type.get("observation", 0),
            "world": by_type.get("world", 0),
            "experience": by_type.get("experience", 0),
            "documents": stats.get("total_documents", 0),
            "links": stats.get("total_links", 0),
            "operations": stats.get("operations_by_status") or {},
            "failed_operations": stats.get("failed_operations", 0),
            "failed_consolidation": stats.get("failed_consolidation", 0),
            "last_write_at": bank.get("last_write_at"),
            "mental_models": models,
            "directives": len(dir_items or []),
            "llm_calls": calls,
            "llm_errors": errors,
            "tokens": tokens,
            "by_operation": series,
        })
    calls, sources = runtime_calls(since, names, sessions, opencode_db, grok_sessions)
    report["runtime_calls"] = {agent: dict(counter) for agent, counter in sorted(calls.items())}
    report["runtime_sources"] = sources
    report["since"] = since.isoformat(timespec="seconds")
    report["openbot_agents"] = sorted(set(names.values()))
    excluded_total = 0
    if probe_entries:
        try:
            period_start = parse_since(period)
        except Exception:
            period_start = None
        for entry in probe_entries:
            when = parse_utc(entry.get("time"))
            if when is None or (period_start is not None and when < period_start):
                continue
            for bank_id, count in (entry.get("by_bank") or {}).items():
                for bank in report["banks"]:
                    if bank["bank_id"] == bank_id:
                        bank["llm_calls"] = max(0, bank["llm_calls"] - int(count))
                        recall_row = bank["by_operation"].get("recall")
                        if recall_row:
                            recall_row["calls"] = max(0, recall_row.get("calls", 0) - int(count))
                        excluded_total += int(count)
                        break
    report["golden_probes_excluded"] = excluded_total
    return report


def recall_call_counts(api: Api, bank_ids: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for bank_id in bank_ids:
        try:
            stats = api.llm_stats(bank_id, period="7d", split_by="operation")
            total = 0
            for bucket in stats.get("buckets", []):
                total += int(((bucket.get("series") or {}).get("recall") or {}).get("calls", 0))
            counts[bank_id] = total
        except Exception:
            counts[bank_id] = 0
    return counts


def load_probe_entries(state_path: Path) -> list[dict]:
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def record_probe_entry(entry: dict, state_path: Path) -> None:
    entries = load_probe_entries(state_path)
    entries.append(entry)
    entries = entries[-400:]
    files.atomic_write_json(state_path, entries, private=True)


# --- Recall quality: golden questions and stale-memory audit -----------------

def fetch_all_memories(api: Api, bank_id: str) -> list[dict]:
    return api.fetch_memories(bank_id)


def parse_json_prefix(text: str):
    try:
        return json.loads(text)
    except Exception:
        pass
    for index, char in enumerate(text):
        if char in "{[":
            try:
                value, _end = json.JSONDecoder().raw_decode(text, index)
                return value
            except Exception:
                break
    return None


def extract_results(text: str, limit: int = 5) -> list[dict]:
    """Extract the first complete recall result objects from full or truncated output."""
    marker = '"results":['
    index = text.find(marker)
    if index < 0:
        return []
    position = index + len(marker)
    decoder = json.JSONDecoder()
    results: list[dict] = []
    length = len(text)
    while len(results) < limit:
        while position < length and text[position] in " \n\r\t,":
            position += 1
        if position >= length or text[position] == "]":
            break
        try:
            obj, end = decoder.raw_decode(text, position)
        except Exception:
            break
        if isinstance(obj, dict):
            results.append(obj)
        position = end
    return results


def extract_from_content(text: str) -> list[dict]:
    value = parse_json_prefix(text)

    def walk(node):
        if isinstance(node, dict):
            results = node.get("results")
            if isinstance(results, list) and results and isinstance(results[0], dict) and "text" in results[0]:
                return results[:5]
            for child in node.values():
                found = walk(child)
                if found:
                    return found
        elif isinstance(node, list):
            if node and all(isinstance(entry, dict) and "text" in entry for entry in node[: min(len(node), 3)]):
                return node[:5]
            for child in node:
                found = walk(child)
                if found:
                    return found
        elif isinstance(node, str):
            if '"results"' in node or '"text"' in node:
                inner = parse_json_prefix(node)
                if inner is not None:
                    found = walk(inner)
                    if found:
                        return found
                if '"results"' in node:
                    return extract_results(node)
        return None

    if value is not None:
        found = walk(value)
        if found:
            return found
    return extract_results(text)


def run_recall(api: Api, bank_id: str, query: str, budget: str, max_tokens: int) -> list[dict]:
    return api.recall(bank_id, query, budget=budget, max_tokens=max_tokens)


def evaluate_golden(api: Api, golden: dict) -> dict:
    recall_cfg = golden.get("recall") or {}
    budget = recall_cfg.get("budget", "low")
    max_tokens = int(recall_cfg.get("max_tokens", 800))
    top_k = int(recall_cfg.get("top_k", 5))
    result = {"config": {"budget": budget, "max_tokens": max_tokens, "top_k": top_k}, "banks": {}, "summary": {}}
    total_retrieval = total_retrieval_hits = total_freshness = total_freshness_passed = 0
    total_questions = total_hits = total_stale_questions = total_stale_occurrences = 0
    for bank_id, bank_cfg in golden.get("banks", {}).items():
        questions = bank_cfg.get("questions") or []
        stale_claims = []
        for claim in bank_cfg.get("stale_claims") or []:
            item = dict(claim)
            item["_regex"] = re.compile(claim["pattern"], re.I)
            item["_since"] = parse_utc(claim.get("stale_since"))
            stale_claims.append(item)
        memories = fetch_all_memories(api, bank_id)
        stored_stale = []
        for memory in memories:
            if memory.get("state") != "valid":
                continue
            text = memory.get("text") or ""
            for claim in stale_claims:
                if claim["_regex"].search(text):
                    stored_stale.append({
                        "claim_id": claim["id"],
                        "description": claim["description"],
                        "fact_id": memory.get("id"),
                        "text": text[:200],
                    })
                    break
        evaluated = []
        retrieval_total = retrieval_hits = freshness_total = freshness_passed = 0
        stale_questions = stale_occurrences = 0
        for question in questions:
            kind = question.get("kind", "retrieval")
            results = run_recall(api, bank_id, question["query"], budget, max_tokens)[:top_k]
            expected_ids = set(question.get("expected_fact_ids") or [])
            patterns = [re.compile(pattern, re.I) for pattern in question.get("match_any") or []]
            hit_rank = None
            matched_fact_id = None
            matched_text = None
            for rank, item in enumerate(results, start=1):
                text = item.get("text") or ""
                if item.get("id") in expected_ids or any(pattern.search(text) for pattern in patterns):
                    hit_rank = rank
                    matched_fact_id = item.get("id")
                    matched_text = text[:240]
                    break
            hit = hit_rank is not None
            stale_hits = []
            for rank, item in enumerate(results, start=1):
                text = item.get("text") or ""
                for claim in stale_claims:
                    if claim["_regex"].search(text):
                        stale_hits.append({
                            "claim_id": claim["id"],
                            "description": claim["description"],
                            "rank": rank,
                            "fact_id": item.get("id"),
                            "text": text[:220],
                        })
                        break
            if kind == "freshness":
                freshness_total += 1
                freshness_passed += 1 if hit else 0
            else:
                retrieval_total += 1
                retrieval_hits += 1 if hit else 0
            if stale_hits:
                stale_questions += 1
                stale_occurrences += len(stale_hits)
            evaluated.append({
                "id": question.get("id"),
                "kind": kind,
                "query": question["query"],
                "expected": question.get("expected"),
                "hit": hit,
                "hit_rank": hit_rank,
                "matched_fact_id": matched_fact_id,
                "matched_text": matched_text,
                "stale_hits": stale_hits,
                "top_results": [
                    {"rank": index, "id": item.get("id"), "type": item.get("type"), "text": (item.get("text") or "")[:220]}
                    for index, item in enumerate(results, start=1)
                ],
            })
        reported = {
            "bank_id": bank_id,
            "questions": evaluated,
            "retrieval_total": retrieval_total,
            "retrieval_hits": retrieval_hits,
            "retrieval_hit_rate": (retrieval_hits / retrieval_total) if retrieval_total else None,
            "freshness_total": freshness_total,
            "freshness_passed": freshness_passed,
            "total": len(evaluated),
            "hits": retrieval_hits + freshness_passed,
            "stale_questions": stale_questions,
            "stale_occurrences": stale_occurrences,
            "stored_stale_facts": len({entry["fact_id"] for entry in stored_stale}),
            "stored_stale_details": stored_stale,
        }
        result["banks"][bank_id] = reported
        total_retrieval += retrieval_total
        total_retrieval_hits += retrieval_hits
        total_freshness += freshness_total
        total_freshness_passed += freshness_passed
        total_questions += len(evaluated)
        total_hits += retrieval_hits + freshness_passed
        total_stale_questions += stale_questions
        total_stale_occurrences += stale_occurrences
    result["summary"] = {
        "questions": total_questions,
        "hits": total_hits,
        "retrieval_total": total_retrieval,
        "retrieval_hits": total_retrieval_hits,
        "retrieval_hit_rate": (total_retrieval_hits / total_retrieval) if total_retrieval else None,
        "freshness_total": total_freshness,
        "freshness_passed": total_freshness_passed,
        "stale_questions": total_stale_questions,
        "stale_occurrences": total_stale_occurrences,
        "stored_stale_facts": sum(bank["stored_stale_facts"] for bank in result["banks"].values()),
    }
    return result


def stale_matches(bank_cfg: dict, results: list[dict], at_time: dt.datetime | None) -> list[dict]:
    matches = []
    claims = []
    for claim in bank_cfg.get("stale_claims") or []:
        item = dict(claim)
        item["_regex"] = re.compile(claim["pattern"], re.I)
        item["_since"] = parse_utc(claim.get("stale_since"))
        claims.append(item)
    for rank, item in enumerate(results[:5], start=1):
        text = item.get("text") or ""
        for claim in claims:
            if at_time is not None and claim["_since"] is not None and at_time < claim["_since"]:
                continue
            if claim["_regex"].search(text):
                matches.append({
                    "claim_id": claim["id"],
                    "description": claim["description"],
                    "truth": claim.get("truth"),
                    "rank": rank,
                    "fact_id": item.get("id"),
                    "text": text[:220],
                })
                break
    return matches


def audit_runtime_recalls(since: dt.datetime, names: dict[str, str], sessions: dict[str, str], golden: dict, opencode_db: str, grok_sessions: str) -> dict:
    banks_cfg = golden.get("banks") or {}
    details = []
    by_agent: dict[str, dict] = collections.defaultdict(lambda: {"calls": 0, "calls_with_results": 0, "stale_calls": 0, "stale_claim_hits": 0})
    since_ms = int(since.timestamp() * 1000)

    def bank_for(agent: str) -> str:
        prefix = agent.lower()
        for candidate in banks_cfg:
            if candidate.split("@")[0].lower() == prefix:
                return candidate
        return ""

    def record(agent: str, bank: str, when: dt.datetime, query: str, results: list[dict]):
        stats = by_agent[agent]
        stats["calls"] += 1
        if results:
            stats["calls_with_results"] += 1
        matches = stale_matches(banks_cfg.get(bank, {}), results, when) if bank in banks_cfg else []
        if matches:
            stats["stale_calls"] += 1
            stats["stale_claim_hits"] += len(matches)
            details.append({
                "time": when.isoformat(timespec="seconds"),
                "agent": agent,
                "bank": bank,
                "query": query,
                "stale_matches": matches,
            })

    # OpenCode
    if os.path.exists(opencode_db):
        dir_to_agent = opencode_sessions(opencode_db, names)
        conn = sqlite_ro.connect_ro(opencode_db)
        pat = re.compile(r"tools\.hindsight\.recall\s*\(")
        for sid, time_created, data in conn.execute(
            "select session_id, time_created, data from session_part where type='tool' and time_created>=? and data like '%tools.hindsight.recall%' order by time_created",
            (since_ms,),
        ):
            try:
                part = json.loads(data)
            except Exception:
                continue
            code = (part.get("state") or {}).get("input", {}).get("code", "")
            occurrences = len(pat.findall(code))
            if not occurrences:
                continue
            agent = dir_to_agent.get(sid, "unknown")
            bank = bank_for(agent)
            content = (part.get("state") or {}).get("content")
            text = "".join(entry.get("text", "") for entry in content if isinstance(entry, dict)) if isinstance(content, list) else ""
            results = extract_from_content(text)
            when = dt.datetime.fromtimestamp(time_created / 1000, dt.timezone.utc)
            qmatch = re.search(r"query\s*:\s*([\"'])(.*?)\1", code, re.S)
            query = qmatch.group(2) if qmatch else "(query not parsed)"
            for _ in range(occurrences):
                record(agent, bank, when, query, results)
        conn.close()

    # Grok
    seen = set()
    for path in glob.glob(os.path.join(grok_sessions, "*", "*", "updates.jsonl")):
        sid = os.path.basename(os.path.dirname(path))
        agent = sessions.get(sid)
        if not agent:
            continue
        if os.path.getmtime(path) < since.timestamp():
            continue
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        calls: dict[str, dict] = {}
        for line in lines:
            if '"MCP"' not in line and '"tool_call"' not in line:
                continue
            try:
                event = json.loads(line)
            except Exception:
                continue
            update = event.get("params", {}).get("update", {})
            session_update = update.get("sessionUpdate")
            if session_update == "tool_call":
                raw = update.get("rawInput") or {}
                if "recall" in str(raw).lower():
                    calls[update.get("toolCallId")] = raw
                continue
            if session_update != "tool_call_update":
                continue
            out = update.get("rawOutput") or {}
            if out.get("type") != "MCP" or out.get("server_name") != "hindsight" or out.get("tool_name") != "recall":
                continue
            key = (sid, update.get("toolCallId"))
            if key in seen:
                continue
            seen.add(key)
            raw_time = event.get("timestamp")
            if isinstance(raw_time, (int, float)):
                when = dt.datetime.fromtimestamp(raw_time / 1000 if raw_time > 1e12 else raw_time, dt.timezone.utc)
            else:
                when = dt.datetime.fromtimestamp(os.path.getmtime(path), dt.timezone.utc)
            if when < since:
                continue
            output = out.get("output")
            text = output.get("OkayOutput") if isinstance(output, dict) else ""
            results = extract_results(text if isinstance(text, str) else "")
            raw = calls.get(update.get("toolCallId")) or {}
            query = "(query not parsed)"
            if isinstance(raw, dict):
                tool_input = raw.get("tool_input")
                if isinstance(tool_input, dict):
                    query = tool_input.get("query") or query
                elif raw.get("query"):
                    query = raw.get("query")
            bank = bank_for(agent)
            record(agent, bank, when, str(query), results)

    total_calls = sum(stat["calls"] for stat in by_agent.values())
    total_with_results = sum(stat["calls_with_results"] for stat in by_agent.values())
    total_stale_calls = sum(stat["stale_calls"] for stat in by_agent.values())
    total_hits = sum(stat["stale_claim_hits"] for stat in by_agent.values())
    return {
        "since": since.isoformat(timespec="seconds"),
        "calls_audited": total_calls,
        "calls_with_results": total_with_results,
        "stale_calls": total_stale_calls,
        "stale_claim_hits": total_hits,
        "by_agent": dict(sorted(by_agent.items())),
        "details": details,
    }


READ_METHODS = {"recall", "reflect", "search", "search_mental_models", "search_pages", "list_memories", "list_banks", "get_bank", "get_bank_stats"}
WRITE_METHODS = {"retain", "sync_retain", "update_memory", "invalidate_memory"}


