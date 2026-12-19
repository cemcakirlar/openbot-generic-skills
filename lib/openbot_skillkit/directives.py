"""Shared helpers for directive frontmatter, template rendering, and skill directives.

Used by ``fleet-sync`` (and any other skill reading ``directives/`` trees or
installed OpenBot skills from ``.openbot/skills-lock.json``). Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

OPENING_FENCE_RE = re.compile(r"\A---[ \t]*\n")
CLOSING_FENCE_RE = re.compile(r"\n---[ \t]*(?:\n|\Z)")
FRONTMATTER_KV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:")
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
REQUIRED_FRONTMATTER_KEYS = ("enabled",)
DEFAULT_TEMPLATE_VARS = ("agent_slug", "agent_name", "agent_id", "host")
SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DEFAULT_SKILL_ORDER = 50


class DirectiveError(RuntimeError):
    """Invalid directive frontmatter, template placeholder, or skill directory."""


def parse_bool(val: str, *, key: str = "enabled") -> bool:
    norm = val.strip().strip("\"'").lower()
    if norm in ("false", "0", "no", "off"):
        return False
    if norm in ("true", "1", "yes", "on"):
        return True
    raise DirectiveError(f"invalid {key} value: {val!r}")


def split_frontmatter(raw: str) -> tuple[str | None, dict[str, str], str]:
    """Return ``(raw_header_or_none, metadata_dict, body)`` for a Markdown fragment.

    YAML frontmatter is optional; plain Markdown files return ``(None, {}, body)``.
    When frontmatter is present, ``enabled`` is required while ``reason`` and any
    other ``key: value`` metadata keys are optional.
    """
    cleaned = raw.lstrip("\ufeff").replace("\r\n", "\n")
    open_match = OPENING_FENCE_RE.match(cleaned)
    if not open_match:
        return None, {}, cleaned.strip()

    after_open = cleaned[open_match.end() :]
    if after_open.startswith("\n"):
        return None, {}, cleaned.strip()

    close_match = CLOSING_FENCE_RE.search(after_open)
    if close_match is None:
        raise DirectiveError("unclosed YAML frontmatter in directive fragment")

    header_block = after_open[: close_match.start()]
    non_empty = [
        ln.strip()
        for ln in header_block.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not non_empty:
        raise DirectiveError(
            f"missing required frontmatter key(s): {', '.join(REQUIRED_FRONTMATTER_KEYS)}"
        )
    if not all(FRONTMATTER_KV_RE.match(ln) for ln in non_empty):
        if any(FRONTMATTER_KV_RE.match(ln) for ln in non_empty):
            raise DirectiveError("invalid YAML frontmatter in directive fragment")
        return None, {}, cleaned.strip()

    meta: dict[str, str] = {}
    for line in non_empty:
        key, val = line.split(":", 1)
        norm_key = key.strip().lower()
        meta[norm_key] = val.strip().strip("\"'")

    missing = [req for req in REQUIRED_FRONTMATTER_KEYS if req not in meta]
    if missing:
        raise DirectiveError(f"missing required frontmatter key(s): {', '.join(missing)}")

    # Validate boolean syntax immediately
    parse_bool(meta["enabled"], key="enabled")

    header_text = cleaned[: open_match.end() + close_match.end()].rstrip()
    body = after_open[close_match.end() :].strip()
    return header_text, meta, body


def parse_fragment(raw: str) -> tuple[bool, dict[str, str], str]:
    """Return ``(enabled, metadata_dict, body)`` for a Markdown directive fragment."""
    header_text, meta, body = split_frontmatter(raw)
    if header_text is None:
        return True, {}, body
    return parse_bool(meta["enabled"], key="enabled"), meta, body


def format_frontmatter_value(value: str | bool | int) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value).replace("\r", " ").replace("\n", " ")
    if text == "" or any(ch in text for ch in (":", "#", '"', "'", "[", "]", "{", "}")):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def build_frontmatter(fields: Mapping[str, str | bool | int]) -> str:
    lines = ["---"]
    for key, value in fields.items():
        lines.append(f"{key}: {format_frontmatter_value(value)}")
    lines.append("---")
    return "\n".join(lines)


def wrap_frontmatter(
    body: str,
    *,
    fields: Mapping[str, str | bool | int] | None = None,
    existing_raw: str | None = None,
    default_frontmatter: bool = True,
) -> str:
    """Wrap body using explicit fields, preserved existing header, or default header."""
    header: str | None = None
    if fields is not None:
        header = build_frontmatter(fields)
    else:
        if default_frontmatter:
            header = '---\nenabled: true\nreason: ""\n---'
        if existing_raw is not None:
            try:
                existing_header, _, _ = split_frontmatter(existing_raw)
                header = existing_header
            except DirectiveError:
                pass
    cleaned_body = body.strip()
    if header is None:
        return f"{cleaned_body}\n" if cleaned_body else ""
    return f"{header}\n\n{cleaned_body}\n" if cleaned_body else f"{header}\n"


def update_frontmatter_fields(raw: str, updates: Mapping[str, str | bool | int]) -> str:
    """Update or append keys in an existing fragment's frontmatter while keeping its body."""
    _, meta, body = split_frontmatter(raw)
    merged: dict[str, str | bool | int] = {}
    for key, val in meta.items():
        if key == "enabled":
            merged[key] = parse_bool(val, key="enabled")
        else:
            merged[key] = val
    for key, val in updates.items():
        merged[key.strip().lower()] = val
    return wrap_frontmatter(body, fields=merged)


def list_fragment_files(folder: pathlib.Path) -> list[pathlib.Path]:
    """Return ordered Markdown fragment paths recursively inside a directives/ directory."""
    return [path for _, path in list_fragment_relpaths(folder)]


def normalize_markdown(text: str) -> str:
    """Strip UTF-8 BOM and normalize line endings to LF."""
    return text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def utf16_len(text: str) -> int:
    """Return length in UTF-16 code units, matching JavaScript ``String.length``."""
    return len(text.encode("utf-16-le")) // 2


def list_fragment_relpaths(folder: pathlib.Path) -> list[tuple[str, pathlib.Path]]:
    """Return ``(posix_relpath, path)`` pairs sorted alphabetically, rejecting case collisions."""
    if not folder.exists():
        return []
    if folder.is_symlink():
        raise DirectiveError(f"{folder} must not be a symlink")
    if not folder.is_dir():
        raise DirectiveError(f"{folder} is not a directory")
    found: list[tuple[str, pathlib.Path]] = []
    seen_folded: dict[str, str] = {}

    def _walk(current: pathlib.Path, prefix: str) -> None:
        for path in sorted(current.iterdir(), key=lambda p: p.name):
            if path.name.startswith((".", "_", "-")):
                continue
            if path.is_symlink():
                raise DirectiveError(f"directive entry must not be a symlink: {path}")
            rel = f"{prefix}/{path.name}" if prefix else path.name
            if path.is_dir():
                _walk(path, rel)
                continue
            if not path.is_file() or path.suffix != ".md":
                continue
            folded = rel.casefold()
            if folded in seen_folded:
                raise DirectiveError(
                    f"case-insensitive directive path collision: {seen_folded[folded]!r} vs {rel!r}"
                )
            seen_folded[folded] = rel
            found.append((rel, path))

    _walk(folder, "")
    found.sort(key=lambda item: item[0])
    return found


def compose_layered_directives(
    layers: Sequence[tuple[str, pathlib.Path]],
) -> tuple[str, list[dict[str, object]]]:
    """Compose ordered directive layers using POSIX relative-path overrides.

    ``enabled: false`` retains its standard meaning and is always ignored.
    Only enabled files participate in override resolution: a later layer's
    enabled file replaces an earlier layer's enabled file at the same relative
    path (even when the later body is empty, which clears that slot).
    """
    active: dict[str, tuple[str, str]] = {}
    entries: list[dict[str, object]] = []
    seen_folded: dict[str, str] = {}

    for layer_name, folder in layers:
        for rel, path in list_fragment_relpaths(folder):
            folded = rel.casefold()
            if folded in seen_folded and seen_folded[folded] != rel:
                raise DirectiveError(
                    f"cross-layer case-insensitive directive path collision: "
                    f"{seen_folded[folded]!r} vs {rel!r}"
                )
            seen_folded[folded] = rel
            raw = normalize_markdown(path.read_text(encoding="utf-8"))
            enabled, meta, body = parse_fragment(raw)
            body_clean = body.strip()
            if not enabled:
                entries.append(
                    {
                        "layer": layer_name,
                        "relpath": rel,
                        "enabled": False,
                        "status": "disabled_ignored",
                        "chars_utf16": 0,
                        "reason": meta.get("reason", ""),
                    }
                )
                continue

            had_prior = rel in active
            if had_prior:
                status = "override" if body_clean else "override_clear"
            else:
                status = "active" if body_clean else "empty"
            active[rel] = (layer_name, body_clean)
            entries.append(
                {
                    "layer": layer_name,
                    "relpath": rel,
                    "enabled": True,
                    "status": status,
                    "chars_utf16": utf16_len(body_clean),
                    "reason": meta.get("reason", ""),
                }
            )

    parts = [active[rel][1] for rel in sorted(active) if active[rel][1]]
    return "\n\n".join(parts), entries


def render_template(
    text: str,
    variables: Mapping[str, str],
    *,
    allowed_vars: Collection[str] = DEFAULT_TEMPLATE_VARS,
) -> str:
    """Substitute whitelisted ``{{var}}`` placeholders; raise on unknown keys."""
    allowed = set(allowed_vars)

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in allowed or name not in variables:
            raise DirectiveError(f"unknown template variable: {{{{{name}}}}}")
        return str(variables[name])

    return PLACEHOLDER_RE.sub(_replace, text)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_skill_frontmatter(skill_md: pathlib.Path) -> dict[str, str]:
    if not skill_md.is_file() or skill_md.is_symlink():
        return {}
    raw = skill_md.read_text(encoding="utf-8").lstrip("\ufeff").replace("\r\n", "\n")
    open_match = OPENING_FENCE_RE.match(raw)
    if not open_match:
        return {}
    after_open = raw[open_match.end() :]
    close_match = CLOSING_FENCE_RE.search(after_open)
    if close_match is None:
        return {}
    header_block = after_open[: close_match.start()]
    meta: dict[str, str] = {}
    for line in header_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or not FRONTMATTER_KV_RE.match(stripped):
            continue
        key, val = stripped.split(":", 1)
        meta[key.strip().lower()] = val.strip().strip("\"'")
    return meta


def read_active_workspace_skills(workspace: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Read enabled managed skills and their ``directives/*.md`` templates from a workspace.

    Reads ``<workspace>/.openbot/skills-lock.json`` (OpenBot's lockfile), skips
    entries with ``enabled: false``, and resolves templates strictly from
    ``<workspace>/.agents/skills/<slug>/directives/``.
    """
    ws = pathlib.Path(workspace)
    lock_path = ws / ".openbot" / "skills-lock.json"
    if not lock_path.exists() and not lock_path.is_symlink():
        return []
    if lock_path.is_symlink():
        raise DirectiveError(f"skills-lock.json must not be a symlink: {lock_path}")
    try:
        lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DirectiveError(f"invalid skills-lock.json at {lock_path}: {exc}") from exc
    if not isinstance(lock_data, dict) or not isinstance(lock_data.get("skills"), (dict, list)):
        raise DirectiveError(f"skills-lock.json at {lock_path} must hold a skills object or list")

    raw_skills = lock_data["skills"]
    entries = raw_skills.values() if isinstance(raw_skills, dict) else raw_skills
    disabled_root = ws / ".openbot" / "skills-disabled"
    skills_root = ws / ".agents" / "skills"

    results: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("enabled") is False:
            continue
        slug = str(entry.get("slug") or entry.get("name") or "").strip()
        if not slug or not SKILL_SLUG_RE.match(slug) or slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        skill_dir = skills_root / slug
        if skill_dir.is_symlink():
            raise DirectiveError(f"installed skill folder must not be a symlink: {skill_dir}")
        if not skill_dir.is_dir():
            # Skip skills only present under .openbot/skills-disabled/ or missing from disk
            if (disabled_root / slug).exists():
                continue
            continue
        fm = _read_skill_frontmatter(skill_dir / "SKILL.md")
        raw_order = fm.get("order", "")
        try:
            order = int(raw_order) if raw_order else DEFAULT_SKILL_ORDER
        except ValueError:
            order = DEFAULT_SKILL_ORDER
        if order < 0 or order > 999:
            order = DEFAULT_SKILL_ORDER
        directives_dir = skill_dir / "directives"
        templates = list_fragment_files(directives_dir) if directives_dir.exists() else []
        version = str(entry.get("version") or entry.get("versionId") or "").strip()
        results.append(
            {
                "slug": slug,
                "name": str(entry.get("name") or slug),
                "version": version,
                "order": order,
                "skill_dir": skill_dir,
                "templates": templates,
            }
        )
    results.sort(key=lambda item: (int(item["order"]), str(item["slug"])))
    return results
