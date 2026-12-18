"""Core helpers for fleet-sync: probing, OpenBot access, security checks, and AGENTS.md composition."""

from __future__ import annotations

import ipaddress
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Mapping

from openbot_skillkit import directives as directives_mod, files, net, paths as skill_paths, sqlite_ro

HOST_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
AGENT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
SAFE_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
ROLE_HEADING_RE = re.compile(r"(?im)^#\s+Role\s+Specifics\b")
OPEN_CODE_FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
CLOSE_CODE_FENCE_RE = re.compile(r"^\s*(```+|~~~+)\s*$")
PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")
MANAGED_HEADER = "<!-- openbot-fleet:managed -->"
AGENT_MARKER = "<!-- openbot-fleet:agent-directives -->"
SKILLS_DIRECTIVES_SUBDIR = "50-skills"
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
MAX_NAME_CHARS = 80
MAX_TITLE_CHARS = 120
MAX_DESCRIPTION_CHARS = 2000
MAX_AGENTS_MD_CHARS = 32_000
TR_FOLD = str.maketrans("\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc", "cgiosuCGIOSU")

SECRET_PATTERNS = (
    re.compile("gh" + r"[sopru]_[A-Za-z0-9]{20,}"),
    re.compile("github" + r"_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile("AK" + r"IA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\bauthorization\s*:\s*bearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]{8,}@"),
    re.compile(
        r"(?i)(?<![A-Za-z0-9_])[A-Za-z0-9_-]*(?:api[_-]?key|secret|token|password)\b\s*[:=]\s*(?:[\"'][^\"'\s]{12,}[\"']|[^\s\"'#]{16,})"
    ),
)


class FleetError(RuntimeError):
    """Operational error with a CLI exit code."""

    def __init__(self, message: str, exit_code: int = 1):
        super().__init__(message)
        self.exit_code = exit_code


def slugify(value: str, *, min_len: int = 1, max_len: int = 63) -> str:
    folded = value.strip().translate(TR_FOLD).lower()
    folded = re.sub(r"[^a-z0-9-]+", "-", folded)
    folded = re.sub(r"-{2,}", "-", folded).strip("-")
    if len(folded) > max_len:
        folded = folded[:max_len].rstrip("-")
    if len(folded) < min_len:
        return ""
    return folded


def require_host_slug(host: str) -> str:
    if not isinstance(host, str) or not HOST_SLUG_RE.match(host):
        raise FleetError(f"invalid host slug: {host!r}")
    return host


def require_agent_slug(slug: str) -> str:
    if not isinstance(slug, str) or not AGENT_SLUG_RE.match(slug):
        raise FleetError(f"invalid agent slug: {slug!r}")
    return slug


def default_host_slug(
    openbot_config: str | os.PathLike[str] | None = None,
    *,
    shared_root: str | os.PathLike[str] | None = None,
) -> str:
    slug, _ = skill_paths.detect_server_name(openbot_config, shared_root=shared_root)
    return slug


def default_os_name() -> str:
    plat = sys.platform.lower()
    if plat == "darwin":
        return "macos"
    if plat.startswith("win"):
        return "windows"
    return "linux"


def detect_runtime() -> str:
    if os.environ.get("OPENBOT_RUNTIME") in ("docker", "native"):
        return os.environ["OPENBOT_RUNTIME"]
    if os.environ.get("container") or (Path("/") / ".dockerenv").exists():
        return "docker"
    return "native"


def probe_openbot_config(
    environ: Mapping[str, str] | None = None,
    *,
    home: Path | None = None,
    platform: str | None = None,
) -> str:
    found = skill_paths.detect_openbot_config(
        environ=environ, home=home, platform_name=platform
    )
    if found is not None:
        return str(found)
    candidates = skill_paths.openbot_user_data_dirs(
        environ=environ, home=home, platform_name=platform
    )
    return str(candidates[0]) if candidates else ""


def probe_agents_root(shared_root: str | os.PathLike[str] | None = None) -> str:
    try:
        shared = skill_paths.shared_root(shared_root)
    except skill_paths.PathError:
        shared = None
    if shared is not None:
        sibling = shared.parent / "Agents"
        if sibling.is_dir():
            return str(sibling)
    fallback = Path.home() / "OpenBot" / "Agents"
    if fallback.is_dir():
        return str(fallback)
    return str(shared.parent / "Agents") if shared is not None else ""


def is_valid_fleet_repo(repo_dir: Path) -> bool:
    if repo_dir.is_symlink():
        return False
    directives_dir = repo_dir / "directives"
    if directives_dir.is_symlink() or (directives_dir.exists() and not directives_dir.is_dir()):
        return False
    return (repo_dir / "hosts").is_dir()


def _ancestors_inside_workspace(start: Path) -> list[Path]:
    out: list[Path] = []
    for base in (start, *start.parents):
        if base.name == "Agents":
            break
        out.append(base)
        if (base / ".openbot").is_dir() or (base / "AGENTS.md").is_file():
            # Keep walking only if parent is not the shared Agents container
            if base.parent.name == "Agents":
                break
    return out


def probe_fleet_repo(cwd: Path | None = None, script_path: Path | None = None) -> str:
    starts = [Path(cwd or Path.cwd()).expanduser().resolve()]
    if script_path is not None:
        starts.append(script_path.expanduser().resolve().parent)
    seen: set[Path] = set()
    for start in starts:
        for base in _ancestors_inside_workspace(start):
            if base in seen:
                continue
            seen.add(base)
            for rel in (Path("developer") / "openbot-fleet", Path("openbot-fleet")):
                candidate = base / rel
                if is_valid_fleet_repo(candidate):
                    return str(candidate)
    return ""


def resolve_fleet_repo(
    raw_path: str,
    *,
    cwd: Path | None = None,
    script_path: Path | None = None,
) -> Path:
    path = Path(raw_path).expanduser()
    if path.is_absolute():
        if path.is_symlink():
            raise FleetError(f"fleet_repo_path must not be a symlink: {path}")
        return path.resolve()
    starts = [Path(cwd or Path.cwd()).expanduser().resolve()]
    if script_path is not None:
        starts.append(script_path.expanduser().resolve().parent)
    seen: set[Path] = set()
    for start in starts:
        for base in _ancestors_inside_workspace(start):
            if base in seen:
                continue
            seen.add(base)
            candidate = base / path
            if not candidate.exists():
                continue
            if candidate.is_symlink():
                raise FleetError(f"fleet_repo_path must not be a symlink: {candidate}")
            resolved = candidate.resolve()
            if files.is_within(resolved, base) and is_valid_fleet_repo(resolved):
                return resolved
    fallback = (starts[0] / path).resolve()
    if ".." in path.parts or not files.is_within(fallback, starts[0]):
        raise FleetError(f"relative fleet_repo_path must stay within workspace: {raw_path}")
    if (starts[0] / path).is_symlink():
        raise FleetError(f"fleet_repo_path must not be a symlink: {starts[0] / path}")
    return fallback


def _is_loopback_host(hostname: str) -> bool:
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
    env = os.environ if environ is None else environ
    override = env.get("OPENBOT_AUTOMATION_DIR", "").strip()
    auto_dir = Path(override).expanduser() if override else openbot_config / "automation"
    if auto_dir.is_symlink():
        raise FleetError("automation directory must not be a symlink")
    url_file = auto_dir / "url"
    token_file = auto_dir / "token"
    if not url_file.is_file() or not token_file.is_file():
        return None
    if url_file.is_symlink() or token_file.is_symlink():
        raise FleetError("automation url/token files must not be symlinks")
    try:
        url = url_file.read_text(encoding="utf-8").strip().rstrip("/")
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not url or not token:
        return None
    norm = net.normalise_url(url)
    if not norm:
        raise FleetError(f"invalid automation listener URL: {url!r}")
    parts = urllib.parse.urlsplit(norm)
    if parts.scheme != "http" or not _is_loopback_host(parts.hostname or "") or parts.path not in ("", "/"):
        raise FleetError(f"automation listener URL must be loopback http: {norm!r}")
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
        raise FleetError("unexpected /v1/agents response shape")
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
        raise FleetError(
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
            raise FleetError(f"agent name must be 1..{MAX_NAME_CHARS} non-whitespace chars")
    if title is not None:
        if len(title) > MAX_TITLE_CHARS:
            raise FleetError(f"agent title exceeds {MAX_TITLE_CHARS} chars")
    if description is not None:
        if not description.strip() or len(description) > MAX_DESCRIPTION_CHARS:
            raise FleetError(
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


def read_db_agents(openbot_config: Path) -> dict[str, dict[str, Any]]:
    db_path = openbot_config / "openbot.db"
    if not db_path.is_file():
        return {}
    if db_path.is_symlink():
        raise FleetError(f"openbot.db must not be a symlink: {db_path}")
    conn = sqlite_ro.connect_ro(db_path)
    try:
        if "projection_agents" not in sqlite_ro.tables(conn):
            return {}
        rows = conn.execute("SELECT agent_id, agent_json FROM projection_agents").fetchall()
    finally:
        conn.close()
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


def resolve_workspace(agents_root: Path, agent_id: str, agent_data: Mapping[str, Any]) -> Path:
    if not SAFE_AGENT_ID_RE.match(agent_id) or ".." in agent_id:
        raise FleetError(f"unsafe agent_id: {agent_id!r}")
    raw_ws = agent_data.get("workspacePath")
    if isinstance(raw_ws, str) and raw_ws.strip():
        ws = Path(raw_ws.strip()).expanduser()
        if ws.is_symlink():
            raise FleetError(f"agent workspace must not be a symlink: {ws}")
        if ws.is_dir():
            return ws
    ws = agents_root / agent_id
    if ws.is_symlink():
        raise FleetError(f"agent workspace must not be a symlink: {ws}")
    if agents_root.is_dir() and not files.is_within(ws, agents_root):
        raise FleetError(f"agent workspace escapes agents_root: {ws}")
    return ws


def resolve_instruction_file(ws: Path) -> Path:
    for fname in INSTRUCTION_FILES:
        candidate = ws / fname
        if candidate.is_symlink():
            raise FleetError(f"instruction file must not be a symlink: {candidate}")
        if candidate.is_file():
            return candidate
    return ws / "AGENTS.md"


def check_local_scripts_readiness(
    openbot_config: Path,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Verify Local Scripts API is active and inspect which DB agents expose it."""
    db_agents = read_db_agents(openbot_config)
    try:
        conn = read_automation_connection(openbot_config, environ)
    except FleetError as exc:
        return {
            "listener_active": True,
            "reachable": False,
            "error": str(exc),
            "db_agent_count": len(db_agents),
            "api_agent_ids": [],
            "missing_agents": [
                {"id": aid, "name": str(doc.get("name") or aid)}
                for aid, doc in sorted(db_agents.items())
            ],
        }
    if conn is None:
        return {
            "listener_active": False,
            "reachable": False,
            "error": "automation url/token files are missing",
            "db_agent_count": len(db_agents),
            "api_agent_ids": [],
            "missing_agents": [
                {"id": aid, "name": str(doc.get("name") or aid)}
                for aid, doc in sorted(db_agents.items())
            ],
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
            "missing_agents": [
                {"id": aid, "name": str(doc.get("name") or aid)}
                for aid, doc in sorted(db_agents.items())
            ],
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

    all_ids = sorted(set(db_agents) | set(api_agents))
    live: list[dict[str, Any]] = []
    for aid in all_ids:
        db_row = db_agents.get(aid)
        api_row = api_agents.get(aid)
        db_present = db_row is not None
        merged: dict[str, Any] = {}
        if db_row:
            merged.update(db_row)
        if api_row:
            # Real OpenBot GET /v1/agents returns {id, name, routines} only; avoid overwriting DB title/description
            if api_row.get("name"):
                merged["name"] = api_row["name"]
            for key in ("title", "description"):
                if key in api_row and api_row[key] is not None and key not in merged:
                    merged[key] = api_row[key]
        if not db_present:
            warnings.append(
                f"agent {aid} is missing from openbot.db; title/description metadata unavailable"
            )
        name = str(merged.get("name") or aid).strip() or aid
        title = str(merged.get("title") or "")
        description = str(merged.get("description") or "")
        ws = resolve_workspace(agents_root, aid, merged)
        instructions_path = resolve_instruction_file(ws)
        instructions_text: str | None = None
        if aid in api_agents and conn is not None:
            try:
                api_text, file_name = api_get_instructions(conn, aid)
                if api_text is not None:
                    instructions_text = api_text
                    if file_name in INSTRUCTION_FILES:
                        instructions_path = ws / file_name
            except net.NetError:
                instructions_text = None
        if instructions_text is None and instructions_path.is_file():
            try:
                instructions_text = instructions_path.read_text(encoding="utf-8")
            except OSError:
                instructions_text = None
        live.append(
            {
                "id": aid,
                "name": name,
                "title": title,
                "description": description,
                "db_present": db_present,
                "workspace": ws,
                "instructions_path": instructions_path,
                "instructions_text": instructions_text,
                "api_accessible": aid in api_agents,
            }
        )
    return live, conn, warnings


def secret_matches(text: str) -> list[str]:
    found: list[str] = []
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            found.append(pattern.pattern)
    return found


def redact_line(line: str) -> str:
    for pattern in SECRET_PATTERNS:
        if pattern.search(line):
            prefix = line[:1] if line[:1] in ("+", "-", " ") else ""
            return f"{prefix}[REDACTED: possible credential]"
    return line


def redact_lines(lines: list[str]) -> list[str]:
    """Redact credential patterns and multiline PEM private-key bodies."""
    redacted: list[str] = []
    in_pem = False
    for line in lines:
        prefix = line[:1] if line[:1] in ("+", "-", " ") else ""
        if PEM_BEGIN_RE.search(line):
            redacted.append(f"{prefix}[REDACTED: possible credential]")
            if not PEM_END_RE.search(line):
                in_pem = True
            continue
        if in_pem:
            redacted.append(f"{prefix}[REDACTED: possible credential]")
            if PEM_END_RE.search(line):
                in_pem = False
            continue
        redacted.append(redact_line(line))
    return redacted


def strip_managed_header(text: str) -> str:
    stripped = text.lstrip("\ufeff")
    if stripped.startswith(MANAGED_HEADER):
        stripped = stripped[len(MANAGED_HEADER) :]
    cleaned_lines = [
        line for line in stripped.splitlines() if line.strip() != AGENT_MARKER
    ]
    return "\n".join(cleaned_lines).strip()


def split_agents_md(text: str) -> tuple[str, str, str]:
    """Return (mode, upper_shared_block, agent_block), skipping fenced code blocks."""
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n")
    if cleaned.startswith(MANAGED_HEADER):
        cleaned = cleaned[len(MANAGED_HEADER) :]
    cleaned = cleaned.strip()
    if not cleaned:
        return "standalone", "", ""
    lines = cleaned.splitlines(keepends=True)
    offset = 0
    in_fence = False
    fence_char = ""
    fence_len = 0
    role_heading_offset: int | None = None
    for line in lines:
        if not in_fence:
            fence_match = OPEN_CODE_FENCE_RE.match(line)
            if fence_match:
                token = fence_match.group(1)
                in_fence = True
                fence_char = token[0]
                fence_len = len(token)
                offset += len(line)
                continue
            if line.strip() == AGENT_MARKER:
                upper = cleaned[:offset].strip()
                agent_body = cleaned[offset + len(line) :].strip()
                return "composed", upper, agent_body
            if role_heading_offset is None and ROLE_HEADING_RE.match(line):
                role_heading_offset = offset
        else:
            close_match = CLOSE_CODE_FENCE_RE.match(line)
            if close_match:
                token = close_match.group(1)
                if token[0] == fence_char and len(token) >= fence_len:
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
        offset += len(line)
    if role_heading_offset is not None:
        upper = cleaned[:role_heading_offset].strip()
        role = cleaned[role_heading_offset:].strip()
        return "composed", upper, role
    return "standalone", "", strip_managed_header(cleaned)


def initial_role_markdown(raw_md: str, agent_name: str) -> str:
    """Normalize a newly registered agent's live instructions into an initial 00-role.md block."""
    mode, _, extracted = split_agents_md(raw_md)
    if mode == "composed" and extracted.strip():
        return extracted.rstrip() + "\n"
    cleaned = strip_managed_header(raw_md).replace("\r\n", "\n").strip()
    if not cleaned:
        return f"# Role Specifics: {agent_name}\n\n- Role details go here.\n"
    lines = cleaned.splitlines()
    first = lines[0].strip()
    if first.startswith("# ") and first[2:].strip().casefold() == agent_name.strip().casefold():
        rest = "\n".join(lines[1:]).lstrip("\n")
        if rest:
            return f"# Role Specifics: {agent_name}\n\n{rest.rstrip()}\n"
        return f"# Role Specifics: {agent_name}\n\n- Role details go here.\n"
    return f"# Role Specifics: {agent_name}\n\n{cleaned}\n"


def detach_agents_md(
    live_text: str | None,
    agent_text: str,
    *,
    mode: str = "composed",
    keep_live_directives: bool = False,
) -> str | None:
    """Compute post-leave live AGENTS.md without fleet/host directives (unless kept)."""
    if live_text is None:
        return None
    if keep_live_directives or mode == "standalone":
        stripped = strip_managed_header(live_text).replace("\r\n", "\n").strip()
        return f"{stripped}\n" if stripped else ""
    split_mode, _, extracted_agent = split_agents_md(live_text)
    if split_mode == "composed":
        body = (
            extracted_agent
            if (extracted_agent.strip() or AGENT_MARKER in live_text)
            else agent_text
        )
    else:
        body = agent_text
    stripped = strip_managed_header(body).replace("\r\n", "\n").strip()
    return f"{stripped}\n" if stripped else ""


def compose_agents_md(
    fleet_text: str,
    host_directives_text: str,
    agent_text: str,
    mode: str = "composed",
) -> str:
    agent_body = agent_text.strip()
    if mode == "standalone":
        return f"{MANAGED_HEADER}\n\n{agent_body}\n" if agent_body else f"{MANAGED_HEADER}\n"
    if mode != "composed":
        raise FleetError(f"invalid agents_md_mode: {mode!r}")
    upper = "\n\n".join(part.strip() for part in (fleet_text, host_directives_text) if part.strip())
    if upper and agent_body:
        return f"{MANAGED_HEADER}\n\n{upper}\n\n{AGENT_MARKER}\n\n{agent_body}\n"
    if upper:
        return f"{MANAGED_HEADER}\n\n{upper}\n\n{AGENT_MARKER}\n"
    if agent_body:
        return f"{MANAGED_HEADER}\n\n{AGENT_MARKER}\n\n{agent_body}\n"
    return f"{MANAGED_HEADER}\n"


def normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def parse_fragment(raw: str) -> tuple[bool, str]:
    """Return (enabled, body) from a Markdown fragment (optional YAML frontmatter)."""
    try:
        enabled, _, body = directives_mod.parse_fragment(raw)
        return enabled, body
    except directives_mod.DirectiveError as exc:
        raise FleetError(str(exc)) from exc


def with_frontmatter(
    body: str,
    existing_raw: str | None = None,
    *,
    default_frontmatter: bool = True,
) -> str:
    """Wrap fragment Markdown body preserving existing frontmatter (or plain style)."""
    return directives_mod.wrap_frontmatter(
        body,
        existing_raw=existing_raw,
        default_frontmatter=default_frontmatter,
    )


def _read_plain_text(path: Path, label: str) -> str:
    if path.is_symlink():
        raise FleetError(f"{label} must not be a symlink")
    return path.read_text(encoding="utf-8")


def list_fragment_files(folder: Path) -> list[Path]:
    """Return ordered Markdown fragment paths recursively inside a directives/ directory."""
    try:
        return directives_mod.list_fragment_files(folder)
    except directives_mod.DirectiveError as exc:
        raise FleetError(str(exc)) from exc


def render_fragments_dir(folder: Path) -> str:
    parts: list[str] = []
    for path in list_fragment_files(folder):
        enabled, body = parse_fragment(path.read_text(encoding="utf-8"))
        if enabled and body:
            parts.append(body)
    return "\n\n".join(parts)


def plan_skill_directives(
    *,
    host: str,
    slug: str,
    agent_name: str,
    agent_id: str,
    workspace: Path,
    agent_directives_dir: Path,
    prune: bool = False,
) -> list[dict[str, Any]]:
    """Compute per-skill directive actions under ``agents/<slug>/directives/50-skills/``."""
    try:
        active_skills = directives_mod.read_active_workspace_skills(workspace)
    except directives_mod.DirectiveError as exc:
        raise FleetError(f"{slug}@{host}: {exc}") from exc

    variables = {
        "agent_slug": slug,
        "agent_name": agent_name,
        "agent_id": agent_id,
        "host": host,
    }
    desired: dict[str, dict[str, Any]] = {}
    for skill in active_skills:
        templates: list[Path] = skill["templates"]
        if not templates:
            continue
        rendered_parts: list[str] = []
        template_version = ""
        for tpl_path in templates:
            raw_tpl = _read_plain_text(tpl_path, str(tpl_path))
            try:
                enabled, meta, body = directives_mod.parse_fragment(raw_tpl)
            except directives_mod.DirectiveError as exc:
                raise FleetError(f"{slug}@{host} ({skill['slug']}): {exc}") from exc
            if not enabled or not body:
                continue
            if not template_version and meta.get("source_version"):
                template_version = meta["source_version"]
            try:
                rendered_parts.append(directives_mod.render_template(body, variables))
            except directives_mod.DirectiveError as exc:
                raise FleetError(f"{slug}@{host} ({skill['slug']}/{tpl_path.name}): {exc}") from exc
        if not rendered_parts:
            continue
        rendered_body = "\n\n".join(rendered_parts)
        if secret_matches(rendered_body):
            raise FleetError(
                f"refusing to inject secret-like content from skill {skill['slug']!r} for {slug}@{host}"
            )
        filename = f"{int(skill['order']):02d}-{skill['slug']}.md"
        source_version = template_version or str(skill.get("version") or "")
        source_hash = directives_mod.sha256_text(rendered_body)
        fields: dict[str, str | bool | int] = {
            "enabled": True,
            "reason": f"managed from installed skill {skill['slug']}",
            "managed_by": "fleet-sync",
            "source_skill": str(skill["slug"]),
            "source_version": source_version,
            "source_hash": source_hash,
        }
        desired[filename] = {
            "skill": str(skill["slug"]),
            "filename": filename,
            "source_version": source_version,
            "source_hash": source_hash,
            "body": rendered_body,
            "content": directives_mod.wrap_frontmatter(rendered_body, fields=fields),
        }

    skills_dir = agent_directives_dir / SKILLS_DIRECTIVES_SUBDIR
    if skills_dir.is_symlink():
        raise FleetError(f"{skills_dir} must not be a symlink")
    if skills_dir.exists() and not skills_dir.is_dir():
        raise FleetError(f"{skills_dir} is not a directory")

    existing: dict[str, tuple[Path, str, bool, dict[str, str], str]] = {}
    if skills_dir.is_dir():
        for path in sorted(skills_dir.iterdir(), key=directives_mod.fragment_sort_key):
            if path.name.startswith("."):
                continue
            if path.is_symlink():
                raise FleetError(f"{path} must not be a symlink")
            if not path.is_file() or path.suffix != ".md":
                continue
            raw = path.read_text(encoding="utf-8")
            try:
                enabled, meta, body = directives_mod.parse_fragment(raw)
            except directives_mod.DirectiveError as exc:
                raise FleetError(f"{slug}@{host} ({path.name}): {exc}") from exc
            existing[path.name] = (path, raw, enabled, meta, body)

    actions: list[dict[str, Any]] = []
    for filename in sorted(set(desired) | set(existing)):
        target_path = skills_dir / filename
        if filename in desired and filename not in existing:
            spec = desired[filename]
            actions.append(
                {
                    "agent": f"{slug}@{host}",
                    "skill": spec["skill"],
                    "file": f"{SKILLS_DIRECTIVES_SUBDIR}/{filename}",
                    "path": target_path,
                    "action": "create",
                    "content": spec["content"],
                }
            )
            continue
        path, raw, cur_enabled, cur_meta, cur_body = existing[filename]
        if cur_meta.get("managed_by") != "fleet-sync":
            actions.append(
                {
                    "agent": f"{slug}@{host}",
                    "skill": cur_meta.get("source_skill") or filename,
                    "file": f"{SKILLS_DIRECTIVES_SUBDIR}/{filename}",
                    "path": path,
                    "action": "unmanaged",
                    "content": None,
                }
            )
            continue
        if cur_meta.get("locked", "").strip().lower() in ("true", "1", "yes", "on"):
            actions.append(
                {
                    "agent": f"{slug}@{host}",
                    "skill": cur_meta.get("source_skill") or filename,
                    "file": f"{SKILLS_DIRECTIVES_SUBDIR}/{filename}",
                    "path": path,
                    "action": "locked",
                    "content": None,
                }
            )
            continue
        if filename in desired:
            spec = desired[filename]
            same = (
                cur_enabled is True
                and cur_meta.get("source_hash") == spec["source_hash"]
                and cur_meta.get("source_version", "") == spec["source_version"]
                and normalize_text(cur_body) == normalize_text(spec["body"])
            )
            actions.append(
                {
                    "agent": f"{slug}@{host}",
                    "skill": spec["skill"],
                    "file": f"{SKILLS_DIRECTIVES_SUBDIR}/{filename}",
                    "path": path,
                    "action": "unchanged" if same else "update",
                    "content": None if same else spec["content"],
                }
            )
            continue
        # Skill is no longer installed/enabled (or stopped shipping directives)
        skill_name = cur_meta.get("source_skill") or filename
        if prune:
            actions.append(
                {
                    "agent": f"{slug}@{host}",
                    "skill": skill_name,
                    "file": f"{SKILLS_DIRECTIVES_SUBDIR}/{filename}",
                    "path": path,
                    "action": "prune",
                    "content": None,
                }
            )
        elif cur_enabled:
            try:
                disabled_content = directives_mod.update_frontmatter_fields(
                    raw,
                    {
                        "enabled": False,
                        "reason": f"skill {skill_name} not installed or disabled on agent",
                    },
                )
            except directives_mod.DirectiveError as exc:
                raise FleetError(f"{slug}@{host} ({path.name}): {exc}") from exc
            actions.append(
                {
                    "agent": f"{slug}@{host}",
                    "skill": skill_name,
                    "file": f"{SKILLS_DIRECTIVES_SUBDIR}/{filename}",
                    "path": path,
                    "action": "disable",
                    "content": disabled_content,
                }
            )
        else:
            actions.append(
                {
                    "agent": f"{slug}@{host}",
                    "skill": skill_name,
                    "file": f"{SKILLS_DIRECTIVES_SUBDIR}/{filename}",
                    "path": path,
                    "action": "unchanged",
                    "content": None,
                }
            )
    return actions


def read_fleet_directives(repo_dir: Path, host: str) -> tuple[str, str]:
    require_host_slug(host)
    fleet_text = render_fragments_dir(repo_dir / "directives")
    host_root = repo_dir / "hosts" / host
    if host_root.is_symlink():
        raise FleetError(f"hosts/{host} must not be a symlink")
    host_text = render_fragments_dir(host_root / "directives")
    return fleet_text, host_text


def load_fleet_host(repo_dir: Path, host: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    require_host_slug(host)
    hosts_root = repo_dir / "hosts"
    if hosts_root.is_symlink():
        raise FleetError("hosts/ must not be a symlink")
    host_dir = hosts_root / host
    if host_dir.is_symlink():
        raise FleetError(f"hosts/{host} must not be a symlink")
    agents_dir = host_dir / "agents"
    if agents_dir.is_symlink():
        raise FleetError(f"hosts/{host}/agents must not be a symlink")
    host_file = host_dir / "host.json"
    if not host_file.exists():
        return None, []
    try:
        host_doc = json.loads(_read_plain_text(host_file, f"hosts/{host}/host.json"))
    except ValueError as exc:
        raise FleetError(f"hosts/{host}/host.json invalid JSON: {exc}") from exc
    if not isinstance(host_doc, dict):
        raise FleetError(f"hosts/{host}/host.json must hold a JSON object")
    agents: list[dict[str, Any]] = []
    agents_dir = host_dir / "agents"
    if agents_dir.exists():
        if agents_dir.is_symlink() or not agents_dir.is_dir():
            raise FleetError(f"hosts/{host}/agents must be a plain directory")
        for entry in sorted(agents_dir.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_symlink():
                raise FleetError(f"hosts/{host}/agents/{entry.name} must not be a symlink")
            if not entry.is_dir():
                continue
            require_agent_slug(entry.name)
            profile_file = entry / "profile.json"
            if not profile_file.is_file():
                continue
            try:
                profile = json.loads(
                    _read_plain_text(profile_file, f"{entry.name}/profile.json")
                )
            except ValueError as exc:
                raise FleetError(f"{entry.name}/profile.json invalid JSON: {exc}") from exc
            if not isinstance(profile, dict):
                raise FleetError(f"{entry.name}/profile.json must hold a JSON object")
            directives_dir = entry / "directives"
            directive_files = list_fragment_files(directives_dir)
            agent_text = render_fragments_dir(directives_dir)
            agents.append(
                {
                    "slug": entry.name,
                    "profile": profile,
                    "agent_text": agent_text,
                    "directives_dir": directives_dir,
                    "directive_files": directive_files,
                    "profile_path": profile_file,
                }
            )
    return host_doc, agents


def assign_unique_slugs(
    live_agents: list[dict[str, Any]],
    existing_agents: list[dict[str, Any]] = (),
) -> dict[str, str]:
    existing_by_id = {
        str(entry["profile"].get("agent_id") or ""): str(entry["slug"])
        for entry in existing_agents
        if entry["profile"].get("agent_id")
    }
    used: set[str] = set()
    mapping: dict[str, str] = {}
    # Reserve existing slugs for agents that remain present on host
    live_ids = {str(a["id"]) for a in live_agents}
    for aid, slug in existing_by_id.items():
        if aid in live_ids and AGENT_SLUG_RE.match(slug) and slug not in used:
            used.add(slug)
            mapping[aid] = slug
    for agent in live_agents:
        aid = str(agent["id"])
        if aid in mapping:
            continue
        base = (
            slugify(str(agent["name"]), min_len=1, max_len=63)
            or slugify(aid, min_len=1, max_len=63)
            or "agent"
        )
        candidate = base
        suffix = 2
        while candidate in used:
            tail = f"-{suffix}"
            candidate = f"{base[: 63 - len(tail)].rstrip('-')}{tail}"
            suffix += 1
        used.add(candidate)
        mapping[aid] = candidate
    return mapping


def match_live_agent(
    fleet_profile: Mapping[str, Any],
    slug: str,
    live_agents: list[dict[str, Any]],
) -> dict[str, Any] | None:
    target_id = str(fleet_profile.get("agent_id") or "").strip()
    if target_id:
        for agent in live_agents:
            if agent["id"] == target_id:
                return agent
        # Do not silently fall back by display name when an explicit agent_id is missing
        return None
    target_name = str(fleet_profile.get("name") or "").strip().casefold()
    if target_name:
        matches = [
            agent for agent in live_agents if str(agent["name"]).strip().casefold() == target_name
        ]
        if len(matches) == 1:
            return matches[0]
    slug_matches = [agent for agent in live_agents if slugify(str(agent["name"])) == slug]
    if len(slug_matches) == 1:
        return slug_matches[0]
    return None


def _git_env() -> dict[str, str]:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def git_pull_ff(repo_dir: Path) -> str:
    env = _git_env()
    status = subprocess.run(
        ["git", "-C", str(repo_dir), "status", "--porcelain"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    if status.returncode != 0:
        raise FleetError(f"git status failed in {repo_dir}: {status.stderr.strip()}")
    if status.stdout.strip():
        raise FleetError(f"fleet repository {repo_dir} has uncommitted changes; pull aborted")
    pull = subprocess.run(
        ["git", "-C", str(repo_dir), "pull", "--ff-only"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    if pull.returncode != 0:
        raise FleetError(f"git pull --ff-only failed: {pull.stderr.strip() or pull.stdout.strip()}")
    return pull.stdout.strip() or "already up to date"


def check_clean_staged_index(repo_dir: Path, allowed_prefixes: list[str]) -> None:
    """Abort if git index has staged changes outside allowed_prefixes."""
    env = _git_env()
    pre_staged = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--cached", "--name-only"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    if pre_staged.returncode != 0:
        raise FleetError(f"git diff --cached failed: {pre_staged.stderr.strip()}")
    staged_lines = [ln.strip() for ln in pre_staged.stdout.splitlines() if ln.strip()]
    unrelated = [
        ln
        for ln in staged_lines
        if not any(ln == p or ln.startswith(p.rstrip("/") + "/") for p in allowed_prefixes)
    ]
    if unrelated:
        raise FleetError(
            "fleet repo has unrelated staged files in index; commit aborted: "
            + ", ".join(unrelated[:5])
        )


def git_commit_paths(
    repo_dir: Path,
    rel_paths: list[str],
    message: str,
    *,
    git_name: str = "",
    git_email: str = "",
) -> str:
    if not rel_paths:
        return "no files to commit"
    env = _git_env()
    check_clean_staged_index(repo_dir, rel_paths)

    add = subprocess.run(
        ["git", "-C", str(repo_dir), "add", "--all", "--", *rel_paths],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    if add.returncode != 0:
        raise FleetError(f"git add failed: {add.stderr.strip()}")
    diff = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--cached", "--quiet", "--", *rel_paths],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    if diff.returncode == 0:
        return "no change to commit"

    cmd = ["git", "-C", str(repo_dir)]
    if git_name:
        cmd.extend(["-c", f"user.name={git_name}"])
    if git_email:
        cmd.extend(["-c", f"user.email={git_email}"])
    cmd.extend(["commit", "-m", message, "--", *rel_paths])
    commit = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    if commit.returncode != 0:
        raise FleetError(f"git commit failed: {commit.stderr.strip() or commit.stdout.strip()}")
    rev = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    return rev.stdout.strip() or "committed"


def run_fleet_check(repo_dir: Path) -> None:
    checker = repo_dir / "scripts" / "check.py"
    if not checker.is_file():
        return
    if checker.is_symlink():
        raise FleetError("openbot-fleet/scripts/check.py must not be a symlink")
    proc = subprocess.run(
        [sys.executable, str(checker), "--quiet"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stdout + proc.stderr).strip()
        raise FleetError(f"openbot-fleet check failed: {detail}")
