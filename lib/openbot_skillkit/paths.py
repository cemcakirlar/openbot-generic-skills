"""Resolve the OpenBot shared config tree and per-skill folders.

``<Shared>/openbot-config`` holds ``skills/<slug>/`` for each skill and
``host/`` for host-wide files no skill owns. The root comes from an explicit
``shared_root`` (the Shared folder holding ``openbot-config``), then
``OPENBOT_SKILLS_HOME`` (which points directly at ``openbot-config``), then
discovery from the environment, the working directory and the user's home.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import unicodedata
from pathlib import Path
from typing import Mapping

CONFIG_HOME_NAME = "openbot-config"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HOST_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
_TR_FOLD = str.maketrans("\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc", "cgiosuCGIOSU")


class PathError(RuntimeError):
    """The shared config root is missing or ambiguous."""


def expand(value: str | os.PathLike[str]) -> Path:
    return Path(value).expanduser()


def is_valid_slug(slug: object) -> bool:
    return isinstance(slug, str) and bool(SLUG_RE.match(slug))


def require_slug(slug: object) -> str:
    if not is_valid_slug(slug):
        raise ValueError(f"not a valid skill slug: {slug!r}")
    assert isinstance(slug, str)
    return slug


def _openbot_root(start: Path) -> Path | None:
    try:
        current = start.expanduser().resolve()
    except OSError:
        return None
    for folder in (current, *current.parents):
        if (folder / "Agents").is_dir() and (folder / "Shared").is_dir():
            return folder
    return None


def _config_home_candidates() -> list[Path]:
    out: list[Path] = []
    shared = os.environ.get("OPENBOT_SHARED_DIR")
    if shared:
        out.append(expand(shared) / CONFIG_HOME_NAME)
    openbot_home = os.environ.get("OPENBOT_HOME")
    if openbot_home:
        out.append(expand(openbot_home) / "Shared" / CONFIG_HOME_NAME)

    root = _openbot_root(Path.cwd())
    if root:
        out.append(root / "Shared" / CONFIG_HOME_NAME)

    home = Path.home()
    fallback = home / "OpenBot" / "Shared" / CONFIG_HOME_NAME
    if fallback.exists() or (
        (home / "OpenBot" / "Agents").is_dir() and (home / "OpenBot" / "Shared").is_dir()
    ):
        out.append(fallback)

    unique: list[Path] = []
    seen: set[str] = set()
    for path in out:
        try:
            key = os.path.normcase(str(path.resolve()))
        except OSError:
            key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def config_home(shared_root: str | os.PathLike[str] | None = None) -> Path:
    """Return the ``openbot-config`` folder for this host."""
    if shared_root is not None:
        return expand(shared_root) / CONFIG_HOME_NAME
    override = os.environ.get("OPENBOT_SKILLS_HOME")
    if override:
        return expand(override)
    candidates = _config_home_candidates()
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise PathError(
            "no OpenBot root found with Agents and Shared folders; "
            "run setup with --shared-root <Shared path> or set OPENBOT_SKILLS_HOME"
        )
    listing = ", ".join(str(path) for path in candidates)
    raise PathError(
        f"more than one OpenBot Shared folder found ({listing}); "
        "run setup with --shared-root <Shared path> or set OPENBOT_SKILLS_HOME"
    )


def shared_root(shared_root_arg: str | os.PathLike[str] | None = None) -> Path:
    """Return the host's Shared folder, the parent of ``openbot-config``."""
    if shared_root_arg is not None:
        return expand(shared_root_arg)
    return config_home().parent


def skill_root(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    """The folder a skill owns under ``openbot-config/skills/<slug>``."""
    return config_home(shared_root) / "skills" / require_slug(slug)


def config_path(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "config.json"


def state_dir(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "state"


def temp_root(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "temp"


def manifest_path(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "manifest.json"


def host_dir(shared_root: str | os.PathLike[str] | None = None) -> Path:
    """Host-wide data shared by every skill; never owned by one skill."""
    return config_home(shared_root) / "host"


def slugify_host(value: str, *, min_len: int = 2, max_len: int = 31) -> str:
    """Normalize a human server name or hostname into a fleet host slug."""
    folded = value.strip().translate(_TR_FOLD)
    folded = unicodedata.normalize("NFKD", folded).encode("ascii", "ignore").decode("ascii").lower()
    folded = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    if len(folded) > max_len:
        folded = folded[:max_len].rstrip("-")
    if len(folded) < min_len or not HOST_SLUG_RE.match(folded):
        return ""
    return folded


def openbot_user_data_dirs(
    environ: Mapping[str, str] | None = None,
    *,
    home: Path | None = None,
    platform_name: str | None = None,
) -> list[Path]:
    """Return candidate OpenBot userData directories in preference order."""
    env = os.environ if environ is None else environ
    override = env.get("OPENBOT_CONFIG_DIR", "").strip()
    if override:
        return [expand(override)]

    plat = (platform_name or sys.platform).lower()
    home_dir = home if home is not None else Path.home()
    candidates: list[Path] = []
    if plat == "darwin":
        candidates.append(home_dir / "Library" / "Application Support" / "OpenBot")
    elif plat.startswith("win"):
        appdata = env.get("APPDATA", "").strip()
        if appdata:
            candidates.append(expand(appdata) / "OpenBot")
        candidates.append(home_dir / "AppData" / "Roaming" / "OpenBot")
    xdg = env.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        candidates.append(expand(xdg) / "OpenBot")
    candidates.append(home_dir / ".config" / "OpenBot")

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def detect_openbot_config(
    environ: Mapping[str, str] | None = None,
    *,
    home: Path | None = None,
    platform_name: str | None = None,
) -> Path | None:
    """Return the active OpenBot userData directory when detectable on disk."""
    for candidate in openbot_user_data_dirs(
        environ=environ, home=home, platform_name=platform_name
    ):
        if (
            (candidate / "openbot.db").is_file()
            or (candidate / "openbot-team-server-v2.json").is_file()
            or (candidate / "automation").is_dir()
        ):
            return candidate
    return None


def _owner_account_id(host_doc: dict[str, object]) -> object:
    members = host_doc.get("members")
    if not isinstance(members, list):
        return None
    for member in members:
        if isinstance(member, dict) and member.get("role") == "owner":
            return member.get("accountId")
    return None


def _team_store_server_slug(openbot_cfg: Path) -> str:
    v2 = openbot_cfg / "openbot-team-server-v2.json"
    if v2.is_file() and not v2.is_symlink():
        try:
            doc = json.loads(v2.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict) and isinstance(doc.get("hosts"), list):
            active_id = doc.get("activeAccountId")
            hosts = [h for h in doc["hosts"] if isinstance(h, dict)]
            chosen = next((h for h in hosts if _owner_account_id(h) == active_id), None)
            if chosen is None and len(hosts) == 1:
                chosen = hosts[0]
            if isinstance(chosen, dict) and isinstance(chosen.get("serverName"), str):
                slug = slugify_host(chosen["serverName"])
                if slug:
                    return slug
    v1 = openbot_cfg / "openbot-team-server-v1.json"
    if v1.is_file() and not v1.is_symlink():
        try:
            doc = json.loads(v1.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict) and isinstance(doc.get("serverName"), str):
            slug = slugify_host(doc["serverName"])
            if slug:
                return slug
    return ""


def _openbot_hosts_record_slug(
    openbot_cfg: Path | None,
    shared: str | os.PathLike[str] | None,
) -> str:
    if openbot_cfg is None:
        return ""
    try:
        root = shared_root(shared)
    except PathError:
        return ""
    hosts_dir = root / "openbot-hosts" / "hosts"
    if not hosts_dir.is_dir():
        return ""
    wanted = os.path.normcase(os.path.abspath(str(openbot_cfg.expanduser())))
    matches: list[str] = []
    for path in sorted(hosts_dir.glob("*/host.json")):
        if path.is_symlink():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        recorded = doc.get("paths")
        if not isinstance(recorded, dict):
            continue
        raw_cfg = recorded.get("openbot_config")
        if not isinstance(raw_cfg, str) or not raw_cfg.strip():
            continue
        if os.path.normcase(os.path.abspath(os.path.expanduser(raw_cfg.strip()))) == wanted:
            slug = slugify_host(str(doc.get("host") or path.parent.name))
            if slug:
                matches.append(slug)
    return matches[0] if len(matches) == 1 else ""


def detect_server_name(
    openbot_config: str | os.PathLike[str] | None = None,
    *,
    shared_root: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Deterministically resolve this OpenBot server's host slug and its source."""
    cfg_dir = (
        expand(openbot_config)
        if openbot_config is not None and str(openbot_config).strip()
        else detect_openbot_config(environ=environ)
    )
    team_slug = _team_store_server_slug(cfg_dir) if cfg_dir is not None else ""
    if team_slug and team_slug != "openbot":
        return team_slug, "openbot-team-server"

    record_slug = _openbot_hosts_record_slug(cfg_dir, shared_root)
    if record_slug:
        return record_slug, "openbot-hosts"

    raw_host = socket.gethostname().split(".", 1)[0]
    host_slug = slugify_host(raw_host)
    if host_slug:
        return host_slug, "hostname"

    if team_slug:
        return team_slug, "openbot-team-server"
    return "", ""


def slugify(value: str, *, min_len: int = 1, max_len: int | None = 63) -> str:
    """Fold Turkish/ASCII text into a lowercase hyphenated slug within bounds."""
    folded = value.strip().translate(_TR_FOLD).lower()
    folded = re.sub(r"[^a-z0-9-]+", "-", folded)
    folded = re.sub(r"-{2,}", "-", folded).strip("-")
    if max_len is not None and len(folded) > max_len:
        folded = folded[:max_len].rstrip("-")
    if len(folded) < min_len:
        return ""
    return folded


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
    platform_name: str | None = None,
) -> str:
    found = detect_openbot_config(environ=environ, home=home, platform_name=platform_name)
    if found is not None:
        return str(found)
    candidates = openbot_user_data_dirs(environ=environ, home=home, platform_name=platform_name)
    return str(candidates[0]) if candidates else ""


def probe_agents_root(root_shared: str | os.PathLike[str] | None = None) -> str:
    try:
        shared = shared_root(root_shared)
    except PathError:
        shared = None
    if shared is not None:
        sibling = shared.parent / "Agents"
        if sibling.is_dir():
            return str(sibling)
    fallback = Path.home() / "OpenBot" / "Agents"
    if fallback.is_dir():
        return str(fallback)
    return str(shared.parent / "Agents") if shared is not None else ""
