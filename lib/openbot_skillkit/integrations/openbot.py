"""OpenBot Local Scripts API client and read-only projection_agents helpers.

Connects only to loopback HTTP listeners exposed via ``<openbot_config>/automation/``
and reads ``projection_agents`` from ``openbot.db`` strictly in read-only mode.
Stdlib only.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import urllib.parse
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import files, net, sqlite_ro

SAFE_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
_API_REDACTION_RE = re.compile(r"\[redacted(?:-[a-z0-9-]+)?\]", re.IGNORECASE)
MAX_NAME_CHARS = 80
MAX_TITLE_CHARS = 120
MAX_DESCRIPTION_CHARS = 2000
MAX_AGENTS_MD_CHARS = 32_000


class OpenBotError(RuntimeError):
    """Invalid OpenBot local data, listener configuration, or API payload."""


def is_loopback_host(hostname: str) -> bool:
    host = hostname.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_automation_connection(
    openbot_config: Path,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, str] | None:
    """Return ``(base_url, token)`` for OpenBot's loopback Local Scripts listener."""
    env = os.environ if environ is None else environ
    override = env.get("OPENBOT_AUTOMATION_DIR", "").strip()
    auto_dir = Path(override).expanduser() if override else openbot_config / "automation"
    if auto_dir.is_symlink():
        raise OpenBotError("automation directory must not be a symlink")
    url_file = auto_dir / "url"
    token_file = auto_dir / "token"
    if not url_file.is_file() or not token_file.is_file():
        return None
    if url_file.is_symlink() or token_file.is_symlink():
        raise OpenBotError("automation url/token files must not be symlinks")
    try:
        url = url_file.read_text(encoding="utf-8").strip().rstrip("/")
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not url or not token:
        return None
    norm = net.normalise_url(url)
    if not norm:
        raise OpenBotError(f"invalid automation listener URL: {url!r}")
    parts = urllib.parse.urlsplit(norm)
    if parts.scheme != "http" or not is_loopback_host(parts.hostname or "") or parts.path not in ("", "/"):
        raise OpenBotError(f"automation listener URL must be loopback http: {norm!r}")
    return norm, token


def api_list_agents(conn: tuple[str, str]) -> list[dict[str, Any]]:
    url, token = conn
    data = net.request_json(
        "GET",
        f"{url}/v1/agents",
        headers={"authorization": f"Bearer {token}"},
        timeout=15,
        direct=True,
    )
    if not isinstance(data, list):
        raise OpenBotError("unexpected /v1/agents response shape")
    return [item for item in data if isinstance(item, dict)]


def api_get_instructions(conn: tuple[str, str], agent_id: str) -> tuple[str | None, str]:
    url, token = conn
    encoded = urllib.parse.quote(agent_id, safe="")
    try:
        data = net.request_json(
            "GET",
            f"{url}/v1/agents/{encoded}/instructions",
            headers={"authorization": f"Bearer {token}"},
            timeout=15,
            direct=True,
        )
    except net.HttpError as exc:
        if exc.status == 404:
            return None, "AGENTS.md"
        raise
    if isinstance(data, dict):
        file_name = str(data.get("fileName") or "AGENTS.md")
        if data.get("exists") is False:
            return None, file_name
        if isinstance(data.get("text"), str):
            return data["text"], file_name
    return None, "AGENTS.md"


def api_set_instructions(
    conn: tuple[str, str],
    agent_id: str,
    text: str,
    *,
    expected: str | None = None,
) -> str:
    if len(text) > MAX_AGENTS_MD_CHARS:
        raise OpenBotError(
            f"instructions exceed OpenBot {MAX_AGENTS_MD_CHARS}-char limit ({len(text)} chars)"
        )
    url, token = conn
    encoded = urllib.parse.quote(agent_id, safe="")
    body: dict[str, Any] = {"text": text}
    if expected is not None:
        body["expected"] = expected
    data = net.request_json(
        "POST",
        f"{url}/v1/agents/{encoded}/instructions",
        payload=body,
        headers={"authorization": f"Bearer {token}"},
        timeout=15,
        direct=True,
    )
    if isinstance(data, dict) and isinstance(data.get("fileName"), str) and data["fileName"]:
        return data["fileName"]
    return "AGENTS.md"


def validate_profile_fields(
    *,
    name: str | None = None,
    title: str | None = None,
    description: str | None = None,
) -> None:
    if name is not None:
        if not name.strip() or len(name) > MAX_NAME_CHARS:
            raise OpenBotError(f"agent name must be 1..{MAX_NAME_CHARS} non-whitespace chars")
    if title is not None:
        if len(title) > MAX_TITLE_CHARS:
            raise OpenBotError(f"agent title exceeds {MAX_TITLE_CHARS} chars")
    if description is not None:
        if not description.strip() or len(description) > MAX_DESCRIPTION_CHARS:
            raise OpenBotError(
                f"agent description must be 1..{MAX_DESCRIPTION_CHARS} non-whitespace chars"
            )


def api_update_profile(
    conn: tuple[str, str],
    agent_id: str,
    *,
    name: str | None = None,
    title: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    validate_profile_fields(name=name, title=title, description=description)
    body: dict[str, str] = {}
    if name is not None:
        body["name"] = name
    if title is not None:
        body["title"] = title
    if description is not None:
        body["description"] = description
    if not body:
        return {}
    url, token = conn
    encoded = urllib.parse.quote(agent_id, safe="")
    data = net.request_json(
        "POST",
        f"{url}/v1/agents/{encoded}/profile",
        payload=body,
        headers={"authorization": f"Bearer {token}"},
        timeout=15,
        direct=True,
    )
    return data if isinstance(data, dict) else {}


def read_db_agents_from_conn(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Read ``projection_agents`` rows from an already-open read-only SQLite connection."""
    if "projection_agents" not in sqlite_ro.tables(conn):
        return {}
    rows = conn.execute("SELECT agent_id, agent_json FROM projection_agents").fetchall()
    agents: dict[str, dict[str, Any]] = {}
    for row in rows:
        agent_id = row[0]
        raw = row[1]
        if not isinstance(agent_id, str) or not isinstance(raw, str):
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict):
            data.setdefault("id", agent_id)
            agents[agent_id] = data
    return agents


def read_db_agents(openbot_config: Path) -> dict[str, dict[str, Any]]:
    db_path = openbot_config / "openbot.db"
    if not db_path.is_file():
        return {}
    if db_path.is_symlink():
        raise OpenBotError(f"openbot.db must not be a symlink: {db_path}")
    conn = sqlite_ro.connect_ro(db_path)
    try:
        return read_db_agents_from_conn(conn)
    finally:
        conn.close()


def resolve_workspace(agents_root: Path, agent_id: str, agent_data: Mapping[str, Any]) -> Path:
    if not SAFE_AGENT_ID_RE.match(agent_id) or ".." in agent_id:
        raise OpenBotError(f"unsafe agent_id: {agent_id!r}")
    raw_ws = agent_data.get("workspacePath")
    if isinstance(raw_ws, str) and raw_ws.strip():
        ws = Path(raw_ws.strip()).expanduser()
        if ws.is_symlink():
            raise OpenBotError(f"agent workspace must not be a symlink: {ws}")
        if agents_root.is_dir() and not files.is_within(ws, agents_root):
            raise OpenBotError(f"agent workspace escapes agents_root: {ws}")
        if ws.is_dir():
            return ws
    ws = agents_root / agent_id
    if ws.is_symlink():
        raise OpenBotError(f"agent workspace must not be a symlink: {ws}")
    if agents_root.is_dir() and not files.is_within(ws, agents_root):
        raise OpenBotError(f"agent workspace escapes agents_root: {ws}")
    return ws


def resolve_instruction_file(ws: Path) -> Path:
    for fname in INSTRUCTION_FILES:
        candidate = ws / fname
        if candidate.is_symlink():
            raise OpenBotError(f"instruction file must not be a symlink: {candidate}")
        if candidate.is_file():
            return candidate
    return ws / "AGENTS.md"


def check_local_scripts_readiness(
    openbot_config: Path,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Verify Local Scripts API is active and inspect which DB agents expose it."""
    db_agents = read_db_agents(openbot_config)
    all_missing = [
        {"id": aid, "name": str(doc.get("name") or aid)}
        for aid, doc in sorted(db_agents.items())
    ]
    try:
        conn = read_automation_connection(openbot_config, environ)
    except OpenBotError as exc:
        return {
            "listener_active": False,
            "reachable": False,
            "error": str(exc),
            "db_agent_count": len(db_agents),
            "api_agent_ids": [],
            "missing_agents": all_missing,
        }
    if conn is None:
        return {
            "listener_active": False,
            "reachable": False,
            "error": "automation url/token files are missing",
            "db_agent_count": len(db_agents),
            "api_agent_ids": [],
            "missing_agents": all_missing,
        }
    try:
        api_agents = api_list_agents(conn)
    except net.NetError as exc:
        return {
            "listener_active": True,
            "reachable": False,
            "error": str(exc),
            "db_agent_count": len(db_agents),
            "api_agent_ids": [],
            "missing_agents": all_missing,
        }
    api_ids = {str(item.get("id") or "") for item in api_agents if item.get("id")}
    missing = [
        {"id": aid, "name": str(doc.get("name") or aid)}
        for aid, doc in sorted(db_agents.items())
        if aid not in api_ids
    ]
    return {
        "listener_active": True,
        "reachable": True,
        "error": None,
        "db_agent_count": len(db_agents),
        "api_agent_ids": sorted(api_ids),
        "missing_agents": missing,
    }


def _merge_agent_metadata(
    aid: str,
    db_row: Mapping[str, Any] | None,
    api_row: Mapping[str, Any] | None,
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if db_row:
        merged.update(db_row)
    if api_row:
        if api_row.get("name"):
            merged["name"] = api_row["name"]
        for key in ("title", "description"):
            if key in api_row and api_row[key] is not None and key not in merged:
                merged[key] = api_row[key]
    merged.setdefault("id", aid)
    return merged


def _read_agent_instructions(
    conn: tuple[str, str] | None,
    aid: str,
    ws: Path,
    api_accessible: bool,
) -> tuple[Path, str | None]:
    instructions_path = resolve_instruction_file(ws)
    instructions_text: str | None = None
    if api_accessible and conn is not None:
        try:
            api_text, file_name = api_get_instructions(conn, aid)
            if api_text is not None:
                if file_name in INSTRUCTION_FILES:
                    instructions_path = ws / file_name
                if _API_REDACTION_RE.search(api_text) and instructions_path.is_file() and not instructions_path.is_symlink():
                    try:
                        instructions_text = instructions_path.read_text(encoding="utf-8")
                    except OSError:
                        instructions_text = api_text
                else:
                    instructions_text = api_text
        except net.NetError:
            instructions_text = None
    if instructions_text is None and instructions_path.is_file():
        try:
            instructions_text = instructions_path.read_text(encoding="utf-8")
        except OSError:
            instructions_text = None
    return instructions_path, instructions_text


def extract_runtime_snapshot(merged: Mapping[str, Any]) -> dict[str, str | None] | None:
    """Return a read-only ``{provider, model, reasoning_effort}`` snapshot (never account IDs)."""
    raw_provider = merged.get("provider")
    provider: str | None = None
    if isinstance(raw_provider, str) and raw_provider.strip():
        provider = raw_provider.strip()
    elif isinstance(raw_provider, Mapping):
        for key in ("id", "name", "slug"):
            val = raw_provider.get(key)
            if isinstance(val, str) and val.strip():
                provider = val.strip()
                break
    raw_model = merged.get("model")
    model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
    raw_effort = merged.get("reasoningEffort")
    effort = raw_effort.strip() if isinstance(raw_effort, str) and raw_effort.strip() else None
    if provider is None and model is None and effort is None:
        return None
    return {"provider": provider, "model": model, "reasoning_effort": effort}


def _build_live_agent(
    *,
    aid: str,
    agents_root: Path,
    conn: tuple[str, str] | None,
    db_row: Mapping[str, Any] | None,
    api_row: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    db_present = db_row is not None
    if not db_present:
        warnings.append(
            f"agent {aid} is missing from openbot.db; title/description metadata unavailable"
        )
    merged = _merge_agent_metadata(aid, db_row, api_row)
    ws = resolve_workspace(agents_root, aid, merged)
    api_accessible = api_row is not None
    instructions_path, instructions_text = _read_agent_instructions(conn, aid, ws, api_accessible)
    runtime = extract_runtime_snapshot(merged)
    return (
        {
            "id": aid,
            "name": str(merged.get("name") or aid).strip() or aid,
            "title": str(merged.get("title") or ""),
            "description": str(merged.get("description") or ""),
            "db_present": db_present,
            "workspace": ws,
            "instructions_path": instructions_path,
            "instructions_text": instructions_text,
            "api_accessible": api_accessible,
            "runtime": runtime,
        },
        warnings,
    )


def load_live_agents(
    *,
    agents_root: Path,
    openbot_config: Path,
    environ: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], tuple[str, str] | None, list[str]]:
    """Discover live agents from openbot.db and Local Scripts API."""
    warnings: list[str] = []
    db_agents = read_db_agents(openbot_config)
    conn = read_automation_connection(openbot_config, environ)
    api_agents: dict[str, dict[str, Any]] = {}
    if conn is not None:
        try:
            for item in api_list_agents(conn):
                aid = str(item.get("id") or "")
                if aid:
                    api_agents[aid] = item
        except net.NetError as exc:
            warnings.append(f"local scripts API unreachable ({exc}); using workspace/DB read-only")
            conn = None

    live: list[dict[str, Any]] = []
    for aid in sorted(set(db_agents) | set(api_agents)):
        record, item_warnings = _build_live_agent(
            aid=aid,
            agents_root=agents_root,
            conn=conn,
            db_row=db_agents.get(aid),
            api_row=api_agents.get(aid),
        )
        warnings.extend(item_warnings)
        live.append(record)
    return live, conn, warnings
