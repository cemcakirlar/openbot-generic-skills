"""Per-skill configuration and ownership manifest.

The config file and manifest live outside the installed skill folder, in
``<Shared>/openbot-config/skills/<slug>/``. ``load`` and ``read_raw`` are
read-only; ``save`` and ``write_manifest`` write atomically and keep the
manifest stable across repeated setup runs.
"""

from __future__ import annotations

import json
import os
import pathlib
from datetime import datetime, timezone
from typing import Any, Iterable

from . import files, paths


class ConfigError(RuntimeError):
    """Base error for unreadable or incomplete skill config."""


class ConfigMissing(ConfigError):
    """The config file or a required value is missing or invalid."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def merge(defaults: dict[str, Any] | None, values: dict[str, Any] | None) -> dict[str, Any]:
    """Return defaults overlaid with non-empty values."""
    out = dict(defaults or {})
    for key, value in (values or {}).items():
        if value is not None and value != "":
            out[key] = value
    return out


def read_raw(skill: str, shared_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    path = paths.config_path(skill, shared_root)
    if not path.is_file():
        raise ConfigMissing(f"config not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigMissing(f"{path} is not readable config: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigMissing(f"{path} must hold a JSON object")
    return data


def load(
    skill: str,
    defaults: dict[str, Any] | None = None,
    shared_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    return merge(defaults, read_raw(skill, shared_root))


def require(
    skill: str,
    keys: Iterable[str],
    defaults: dict[str, Any] | None = None,
    shared_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    data = load(skill, defaults, shared_root)
    missing = [key for key in keys if data.get(key) in (None, "")]
    if missing:
        raise ConfigMissing("missing config values: " + ", ".join(missing))
    return data


def save(
    skill: str,
    values: dict[str, Any],
    shared_root: str | os.PathLike[str] | None = None,
) -> pathlib.Path:
    if not isinstance(values, dict):
        raise ValueError("config values must be a JSON object")
    path = paths.config_path(skill, shared_root)
    files.atomic_write_json(path, values, private=True)
    return path


def _relative_owned_items(owned: object) -> list[str]:
    if not isinstance(owned, list) or not owned:
        raise ValueError("manifest owned must be a non-empty list")
    out: list[str] = []
    for item in owned:
        if not isinstance(item, str) or not item:
            raise ValueError("manifest owned entries must be relative paths")
        pure = pathlib.PurePosixPath(item)
        if pure.is_absolute() or ".." in pure.parts or "\\" in item:
            raise ValueError(f"manifest owned path escapes the skill folder: {item}")
        out.append(item)
    return out


def _string_list(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"manifest {label} must be a list of strings")
    return list(value)


def read_manifest(
    skill: str, shared_root: str | os.PathLike[str] | None = None
) -> tuple[dict[str, Any] | None, str | None]:
    """Return ``(manifest, error)``; a missing manifest is reported as missing."""
    path = paths.manifest_path(skill, shared_root)
    if not path.is_file():
        return None, "manifest.json missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"manifest.json unreadable: {exc}"
    if not isinstance(data, dict):
        return None, "manifest.json must hold a JSON object"
    if data.get("schema_version") != 1 or isinstance(data.get("schema_version"), bool):
        return None, "manifest.json schema_version must be 1"
    if data.get("slug") != skill:
        return None, "manifest.json slug does not match its folder"
    try:
        _relative_owned_items(data.get("owned"))
        _string_list(data.get("shared_refs", []), "shared_refs")
        _string_list(data.get("routine_patterns", [skill]), "routine_patterns")
    except ValueError as exc:
        return None, str(exc)
    return data, None


def write_manifest(
    skill: str,
    *,
    owned: Iterable[str] = ("config.json", "state", "temp"),
    shared_refs: Iterable[str] = (),
    routine_patterns: Iterable[str] | None = None,
    shared_root: str | os.PathLike[str] | None = None,
) -> pathlib.Path:
    """Write the ownership manifest atomically; keep the first registration time."""
    skill = paths.require_slug(skill)
    owned_list = _relative_owned_items(list(owned))
    shared_list = [str(item) for item in shared_refs]
    patterns_list = [str(item) for item in (routine_patterns if routine_patterns is not None else [skill])]
    path = paths.manifest_path(skill, shared_root)

    registered_at: str | None = None
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
        if isinstance(existing, dict) and existing.get("slug") == skill:
            value = existing.get("registered_at")
            if isinstance(value, str) and value:
                registered_at = value
    data = {
        "schema_version": 1,
        "slug": skill,
        "registered_at": registered_at or _utc_now(),
        "owned": owned_list,
        "shared_refs": shared_list,
        "routine_patterns": patterns_list,
    }
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if path.is_file():
        try:
            if path.read_text(encoding="utf-8") == text:
                return path
        except OSError:
            pass
    files.atomic_write_text(path, text, private=True)
    return path
