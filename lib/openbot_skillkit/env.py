"""Host environment discovery and OpenBot vault key lookup.

The API key value is only returned by ``resolve_api_key`` for the single
command that needs it. Status dictionaries never contain the secret value and
can be printed safely.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Mapping

ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class KeyMissing(RuntimeError):
    """The requested API key is absent or ambiguous; exit 2 from the CLI."""

    def __init__(self, status: dict[str, object]):
        self.status = status
        name = status.get("name", "?")
        source = status.get("source")
        if source == "ambiguous":
            message = (
                f"API key {name} exists in more than one vault folder; "
                "inject it through the environment of this command or set OPENBOT_VAULT_DIR"
            )
        elif source == "invalid_name":
            message = f"not a valid environment or vault key name: {name!r}"
        else:
            message = (
                f"API key {name} is not set in the environment or in the OpenBot vault"
            )
        super().__init__(message)


def is_valid_env_name(name: object) -> bool:
    return isinstance(name, str) and bool(ENV_NAME_RE.match(name))


def _vault_candidates(
    environ: Mapping[str, str] | None = None,
    *,
    home: Path | None = None,
    platform: str | None = None,
) -> list[Path]:
    env = os.environ if environ is None else environ
    override = env.get("OPENBOT_VAULT_DIR")
    if override and override.strip():
        return [Path(override.strip()).expanduser()]

    plat = (platform or sys.platform).lower()
    home_dir = home if home is not None else Path.home()
    candidates: list[Path] = []
    if plat == "darwin":
        candidates.append(home_dir / "Library" / "Application Support" / "OpenBot" / "agent-api-keys" / ".vault")
    elif plat.startswith("win"):
        appdata = env.get("APPDATA")
        if appdata and appdata.strip():
            candidates.append(Path(appdata.strip()).expanduser() / "OpenBot" / "agent-api-keys" / ".vault")
        candidates.append(home_dir / "AppData" / "Roaming" / "OpenBot" / "agent-api-keys" / ".vault")

    xdg = env.get("XDG_CONFIG_HOME")
    if xdg and xdg.strip():
        candidates.append(Path(xdg.strip()).expanduser() / "OpenBot" / "agent-api-keys" / ".vault")
    candidates.append(home_dir / ".config" / "OpenBot" / "agent-api-keys" / ".vault")

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _default_vault_root(
    environ: Mapping[str, str] | None = None,
    *,
    home: Path | None = None,
    platform: str | None = None,
) -> Path:
    candidates = _vault_candidates(environ, home=home, platform=platform)
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def _scan_vault_dir(name: str, root: Path) -> tuple[str, Path | None]:
    if not root.is_dir():
        return "missing", None
    direct = root / name
    if direct.is_file():
        return "vault", direct
    matches: list[Path] = []
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return "missing", None
    for child in children:
        if not child.is_dir():
            continue
        candidate = child / name
        if candidate.is_file():
            matches.append(candidate)
    if len(matches) == 1:
        return "vault", matches[0]
    if len(matches) > 1:
        return "ambiguous", None
    return "missing", None


def _vault_lookup(
    name: str,
    vault_root: str | os.PathLike[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> tuple[str, Path | None]:
    if vault_root is not None:
        return _scan_vault_dir(name, Path(vault_root).expanduser())
    for candidate in _vault_candidates(environ, home=home, platform=platform):
        source, path = _scan_vault_dir(name, candidate)
        if source in ("vault", "ambiguous"):
            return source, path
    return "missing", None


def api_key_status(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
    vault_root: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    """Describe whether a key exists without returning its value."""
    env = os.environ if environ is None else environ
    if not is_valid_env_name(name):
        return {
            "name": name,
            "present": False,
            "source": "invalid_name",
            "path": None,
            "detail": "not a valid environment or vault key name",
        }
    value = env.get(name, "")
    if value and value.strip():
        return {
            "name": name,
            "present": True,
            "source": "env",
            "path": None,
            "detail": "environment variable",
        }
    source, path = _vault_lookup(name, vault_root, environ=env)
    if source == "vault" and path is not None:
        try:
            content = path.read_text(encoding="utf-8").strip()
        except OSError:
            content = ""
        if content:
            return {
                "name": name,
                "present": True,
                "source": "vault",
                "path": str(path),
                "detail": "OpenBot vault",
            }
        source = "missing"
    if source == "ambiguous":
        return {
            "name": name,
            "present": False,
            "source": "ambiguous",
            "path": None,
            "detail": "found in more than one vault folder",
        }
    return {
        "name": name,
        "present": False,
        "source": "missing",
        "path": None,
        "detail": "not found",
    }


def resolve_api_key(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
    vault_root: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Return ``(value, source)`` for the single command that needs the key."""
    env = os.environ if environ is None else environ
    status = api_key_status(name, environ=env, vault_root=vault_root)
    if not status.get("present"):
        raise KeyMissing(status)
    if status.get("source") == "env":
        return env[name].strip(), "env"
    path = Path(str(status.get("path")))
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        raise KeyMissing({**status, "present": False, "source": "missing", "detail": "empty key file"})
    return value, "vault"
