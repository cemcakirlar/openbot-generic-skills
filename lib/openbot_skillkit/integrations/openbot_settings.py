"""OS-agnostic OpenBot host preference and shared-instructions helpers.

Manages the subset of ``<openbot_config>/openbot-*-v1.json`` / ``v3.json``
files that are safe, deterministic, and secret-free across Linux, macOS,
Windows, and Docker hosts. Does not manage container/environment variables,
credentials, vaults, or ``openbot.db``. Stdlib only.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .. import directives, files

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - Python <3.9 fallback
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment,misc]

SHARED_INSTRUCTIONS_FILE = "openbot-server-shared-instructions-v1.json"
SHARED_INSTRUCTIONS_MAX_UTF16 = 8_000
APPROVAL_AUTOMATION_V3_FILE = "openbot-approval-automation-v3.json"
APPROVAL_AUTOMATION_V2_FILE = "openbot-approval-automation-v2.json"
APPROVAL_AUTOMATION_V1_FILE = "openbot-approval-automation-v1.json"

APPLIED_MARKER_FILE = ".fleet-shared-instructions-applied.json"
BACKUPS_DIRNAME = ".fleet-backups"
MAX_BACKUPS = 5
LOCK_FILE = ".fleet-settings.lock"
STAGED_MANIFEST_FILE = "manifest.json"
STAGED_SCHEMA_VERSION = 1
MAX_STAGED_FILE_BYTES = 256 * 1024

MIN_PLAN_START_AFTER_MS = 5_000
MAX_PLAN_START_AFTER_MS = 2_147_483_647
MIN_AUTOMATION_RUNS_PER_HOUR = 1
MAX_AUTOMATION_RUNS_PER_HOUR = 10_000
HOST_AGENT_LIMIT_MAX = 500
HOST_TURN_LIMIT_MAX = 128
HOST_AGENT_TASK_LIMIT_MAX = 64
AGENT_MEMORY_LIMITS = (64, 128, 256, 512)
MEMORY_REVIEW_INTERVALS = (0, 10, 20, 40)
BUSY_MESSAGE_MODES = ("queue", "steer")
SKILL_LEARNING_MODES = ("automatic", "ask", "off")
RESPONSE_STYLES = ("natural", "classic")
REMOTE_CONTROL_ACCESS_LEVELS = ("owner", "admins", "members")

FORBIDDEN_SETTINGS_KEYS = frozenset(
    {
        "env",
        "autoApproveOverrides",
        "providerAccountId",
        "apiKey",
        "token",
        "secret",
    }
)
HOST_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
IANA_FALLBACK_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+){0,2}$")
XML_RESERVED_TAGS = (
    "<openbot_agent_context",
    "</openbot_agent_context",
    "<agent_profile",
    "</agent_profile",
    "<agent_instructions",
    "</agent_instructions",
    "<about_user",
    "</about_user",
    "<rules_for_every_agent",
    "</rules_for_every_agent",
)

Validator = Callable[[object], str | None]


class SettingsError(RuntimeError):
    """Invalid OpenBot setting, staged payload, symlink, or unsafe filesystem state."""


@dataclass(frozen=True)
class SettingSpec:
    logical_path: str
    filename: str
    version: int
    upstream_key: str
    validator: Validator
    security_sensitive: bool = False


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_bool(value: object) -> str | None:
    return None if isinstance(value, bool) else "must be a boolean"


def _check_int_range(low: int, high: int, *, nullable: bool = False) -> Validator:
    def _validate(value: object) -> str | None:
        if value is None and nullable:
            return None
        if not _is_strict_int(value):
            suffix = " or null" if nullable else ""
            return f"must be an integer{suffix}"
        assert isinstance(value, int)
        if value < low or value > high:
            return f"must be in range {low}..{high}"
        return None

    return _validate


def _check_plan_start_after_ms(value: object) -> str | None:
    if value is None:
        return None
    if not _is_strict_int(value):
        return "must be an integer or null"
    assert isinstance(value, int)
    if value < MIN_PLAN_START_AFTER_MS or value > MAX_PLAN_START_AFTER_MS:
        return f"must be in range {MIN_PLAN_START_AFTER_MS}..{MAX_PLAN_START_AFTER_MS}"
    if value % 1_000 != 0:
        return "must be a multiple of 1000"
    return None


def _check_turn_limit(value: object) -> str | None:
    if value is None or value == "unlimited":
        return None
    if not _is_strict_int(value):
        return 'must be an integer, "unlimited", or null'
    assert isinstance(value, int)
    if value < 1 or value > HOST_TURN_LIMIT_MAX:
        return f"must be in range 1..{HOST_TURN_LIMIT_MAX}"
    return None


def _check_enum(allowed: tuple[object, ...]) -> Validator:
    def _validate(value: object) -> str | None:
        for candidate in allowed:
            if type(value) is type(candidate) and value == candidate:
                return None
        return f"must be one of {list(allowed)!r}"

    return _validate


def _check_timezone(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        return "must be a non-empty IANA timezone string (<=128 chars) or null"
    if ZoneInfo is not None:
        try:
            ZoneInfo(value)
            return None
        except ZoneInfoNotFoundError:
            # Windows without tzdata can lack IANA DB; fall back to syntactic check.
            if os.name == "nt" and IANA_FALLBACK_RE.match(value):
                return None
            return f"unknown IANA timezone: {value!r}"
    if not IANA_FALLBACK_RE.match(value):
        return f"invalid timezone format: {value!r}"
    return None


SETTING_SPECS: tuple[SettingSpec, ...] = (
    SettingSpec("agent_defaults.allowAutomation", "openbot-agent-defaults-v1.json", 1, "allowAutomation", _check_bool),
    SettingSpec("agent_defaults.allowNewChat", "openbot-agent-defaults-v1.json", 1, "allowNewChat", _check_bool),
    SettingSpec("agent_defaults.quickAcknowledgement", "openbot-agent-defaults-v1.json", 1, "quickAcknowledgement", _check_bool),
    SettingSpec("agent_defaults.planStartAfterMs", "openbot-agent-defaults-v1.json", 1, "planStartAfterMs", _check_plan_start_after_ms),
    SettingSpec(
        "agent_defaults.automationRunsPerHour",
        "openbot-agent-defaults-v1.json",
        1,
        "automationRunsPerHour",
        _check_int_range(MIN_AUTOMATION_RUNS_PER_HOUR, MAX_AUTOMATION_RUNS_PER_HOUR),
    ),
    SettingSpec("agent_defaults.commitCoAuthor", "openbot-agent-defaults-v1.json", 1, "commitCoAuthor", _check_bool),
    SettingSpec(
        "approval_automation.defaultAutoApprove",
        APPROVAL_AUTOMATION_V3_FILE,
        3,
        "defaultAutoApprove",
        _check_bool,
        security_sensitive=True,
    ),
    SettingSpec(
        "host_limits.agent_limit",
        "openbot-host-agent-limit-v1.json",
        1,
        "limit",
        _check_int_range(1, HOST_AGENT_LIMIT_MAX, nullable=True),
    ),
    SettingSpec("host_limits.turn_limit", "openbot-host-turn-limits-v1.json", 1, "turnLimit", _check_turn_limit),
    SettingSpec(
        "host_limits.agent_task_limit",
        "openbot-host-turn-limits-v1.json",
        1,
        "agentTaskLimit",
        _check_int_range(1, HOST_AGENT_TASK_LIMIT_MAX, nullable=True),
    ),
    SettingSpec(
        "host_limits.memory_limit",
        "openbot-agent-memory-limit-v1.json",
        1,
        "limit",
        _check_enum(AGENT_MEMORY_LIMITS),
    ),
    SettingSpec("updates.autoDownload", "openbot-update-preference-v1.json", 1, "autoDownload", _check_bool),
    SettingSpec(
        "updates.allowRemoteUpdates",
        "openbot-update-preference-v1.json",
        1,
        "allowRemoteUpdates",
        _check_bool,
        security_sensitive=True,
    ),
    SettingSpec(
        "updates.autoInstall",
        "openbot-update-preference-v1.json",
        1,
        "autoInstall",
        _check_bool,
        security_sensitive=True,
    ),
    SettingSpec("updates.earlyAccess", "openbot-update-preference-v1.json", 1, "earlyAccess", _check_bool),
    SettingSpec("timezone", "openbot-server-timezone-v1.json", 1, "timezone", _check_timezone),
    SettingSpec("busy_message_mode", "openbot-busy-message-mode-v1.json", 1, "mode", _check_enum(BUSY_MESSAGE_MODES)),
    SettingSpec("skill_learning", "openbot-skill-learning-v1.json", 1, "mode", _check_enum(SKILL_LEARNING_MODES)),
    SettingSpec("memory_review", "openbot-memory-review-v1.json", 1, "interval", _check_enum(MEMORY_REVIEW_INTERVALS)),
    SettingSpec("response_style", "openbot-server-personality-v1.json", 1, "responseStyle", _check_enum(RESPONSE_STYLES)),
    SettingSpec(
        "remote_control_policy.access",
        "openbot-remote-control-policy-v1.json",
        1,
        "access",
        _check_enum(REMOTE_CONTROL_ACCESS_LEVELS),
        security_sensitive=True,
    ),
    SettingSpec(
        "remote_control_policy.askOnHost",
        "openbot-remote-control-policy-v1.json",
        1,
        "askOnHost",
        _check_bool,
        security_sensitive=True,
    ),
)

SPECS_BY_PATH: dict[str, SettingSpec] = {spec.logical_path: spec for spec in SETTING_SPECS}
SPECS_BY_FILE: dict[str, list[SettingSpec]] = {}
for _spec in SETTING_SPECS:
    SPECS_BY_FILE.setdefault(_spec.filename, []).append(_spec)

ALLOWED_FILE_VERSIONS: dict[str, int] = {
    SHARED_INSTRUCTIONS_FILE: 1,
    **{spec.filename: spec.version for spec in SETTING_SPECS},
}
SENSITIVE_FILENAMES = frozenset(spec.filename for spec in SETTING_SPECS if spec.security_sensitive)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _require_host_slug(host: str) -> str:
    if not HOST_SLUG_RE.match(host):
        raise SettingsError(f"invalid host slug: {host!r}")
    return host


def reject_symlink_chain(path: Path, *, stop_at: Path | None = None) -> None:
    """Reject symlinks on ``path`` and existing ancestors up to ``stop_at``.

    When ``stop_at`` is omitted, only ``path`` itself is checked so OS-level
    compatibility symlinks on system temp roots are not rejected.
    """
    raw = Path(os.path.abspath(str(path)))
    if stop_at is None:
        if raw.is_symlink():
            raise SettingsError(f"symlink is not allowed: {raw}")
        return
    stop = Path(os.path.abspath(str(stop_at)))
    current = raw
    while True:
        if current.is_symlink():
            raise SettingsError(f"symlink is not allowed: {current}")
        if current == stop:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent


def _read_json_dict(path: Path, *, label: str, stop_at: Path | None = None) -> dict[str, object]:
    reject_symlink_chain(path, stop_at=stop_at)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SettingsError(f"cannot read {label}: {exc}") from exc
    try:
        data: object = json.loads(raw)
    except ValueError as exc:
        raise SettingsError(f"invalid JSON in {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise SettingsError(f"{label} must hold a JSON object")
    return data


def _check_reserved_xml_tags(text: str, label: str) -> None:
    lowered = text.lower()
    for tag in XML_RESERVED_TAGS:
        if tag in lowered:
            raise SettingsError(f"{label} must not contain reserved prompt tag {tag!r}")


def _validate_shared_text(text: str, label: str) -> str:
    normalized = directives.normalize_markdown(text).strip()
    count = directives.utf16_len(normalized)
    if count > SHARED_INSTRUCTIONS_MAX_UTF16:
        raise SettingsError(
            f"{label} exceeds OpenBot {SHARED_INSTRUCTIONS_MAX_UTF16} UTF-16 code-unit limit ({count})"
        )
    if normalized:
        _check_reserved_xml_tags(normalized, label)
    return normalized


def _allowed_tree() -> dict[str, object]:
    tree: dict[str, object] = {}
    for spec in SETTING_SPECS:
        parts = spec.logical_path.split(".")
        cursor = tree
        for part in parts[:-1]:
            existing = cursor.get(part)
            if not isinstance(existing, dict):
                existing = {}
                cursor[part] = existing
            cursor = existing
        cursor[parts[-1]] = spec
    return tree


_ALLOWED_TREE = _allowed_tree()


def validate_settings_document(data: Mapping[str, object], *, label: str = "settings") -> dict[str, object]:
    """Validate a ``settings.json`` object against the strict OS-agnostic allowlist."""
    if not isinstance(data, dict):
        raise SettingsError(f"{label} must be a JSON object")
    if "schema" not in data:
        raise SettingsError(f"{label}: missing required 'schema' field")
    schema_ver = data["schema"]
    if not _is_strict_int(schema_ver) or schema_ver != 1:
        raise SettingsError(f"{label}: 'schema' must be integer 1")

    def _walk(node: Mapping[str, object], allowed: Mapping[str, object], prefix: str) -> dict[str, object]:
        out: dict[str, object] = {}
        for key, value in node.items():
            if key == "schema" and prefix == "":
                out[key] = 1
                continue
            if key in FORBIDDEN_SETTINGS_KEYS:
                raise SettingsError(f"{label}: forbidden key {prefix + key!r}")
            if key not in allowed:
                raise SettingsError(f"{label}: unknown key {prefix + key!r}")
            target = allowed[key]
            if isinstance(target, SettingSpec):
                err = target.validator(value)
                if err is not None:
                    raise SettingsError(f"{label}: {target.logical_path} {err}")
                out[key] = value
            else:
                if not isinstance(value, dict):
                    raise SettingsError(f"{label}: {prefix + key} must be an object")
                assert isinstance(target, dict)
                out[key] = _walk(value, target, f"{prefix}{key}.")
        return out

    return _walk(data, _ALLOWED_TREE, "")


def deep_merge_settings(defaults: Mapping[str, object], overrides: Mapping[str, object]) -> dict[str, object]:
    """Deep-merge ``overrides`` onto ``defaults`` where explicit ``null`` overrides."""
    merged: dict[str, object] = {}
    for key, value in defaults.items():
        if key == "schema":
            continue
        merged[key] = dict(value) if isinstance(value, dict) else value
    for key, value in overrides.items():
        if key == "schema":
            continue
        base = merged.get(key)
        if isinstance(value, dict) and isinstance(base, dict):
            merged[key] = deep_merge_settings(base, value)
        else:
            merged[key] = dict(value) if isinstance(value, dict) else value
    return merged


def flatten_settings(data: Mapping[str, object]) -> dict[str, object]:
    """Flatten a nested settings mapping into ``logical_path -> value`` pairs."""
    flat: dict[str, object] = {}

    def _walk(node: Mapping[str, object], prefix: str) -> None:
        for key, value in node.items():
            if key == "schema" and prefix == "":
                continue
            path = f"{prefix}{key}"
            if isinstance(value, dict):
                _walk(value, f"{path}.")
            elif path in SPECS_BY_PATH:
                flat[path] = value

    _walk(data, "")
    return flat


def unflatten_settings(flat: Mapping[str, object]) -> dict[str, object]:
    """Build a nested ``settings.json`` document (with ``schema: 1``) from flat pairs."""
    root: dict[str, object] = {"schema": 1}
    for path in sorted(flat):
        parts = path.split(".")
        cursor = root
        for part in parts[:-1]:
            nxt = cursor.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                cursor[part] = nxt
            cursor = nxt
        cursor[parts[-1]] = flat[path]
    return root


def load_effective_settings(fleet_repo: Path, host: str) -> dict[str, object]:
    """Load and deep-merge ``settings/defaults.json`` and ``hosts/<host>/settings.json``."""
    slug = _require_host_slug(host)
    repo = Path(fleet_repo)
    reject_symlink_chain(repo)
    defaults_path = repo / "settings" / "defaults.json"
    host_path = repo / "hosts" / slug / "settings.json"
    defaults: dict[str, object] = {"schema": 1}
    host_cfg: dict[str, object] = {"schema": 1}
    if defaults_path.exists() or defaults_path.is_symlink():
        defaults = validate_settings_document(
            _read_json_dict(defaults_path, label="settings/defaults.json", stop_at=repo),
            label="settings/defaults.json",
        )
    if host_path.exists() or host_path.is_symlink():
        host_cfg = validate_settings_document(
            _read_json_dict(host_path, label=f"hosts/{slug}/settings.json", stop_at=repo),
            label=f"hosts/{slug}/settings.json",
        )
    return deep_merge_settings(defaults, host_cfg)


def _read_optional_markdown_fragment(path: Path, *, label: str, stop_at: Path) -> tuple[bool, str] | None:
    if not path.exists() and not path.is_symlink():
        return None
    reject_symlink_chain(path, stop_at=stop_at)
    if not path.is_file():
        raise SettingsError(f"{label} must be a regular file")
    raw = directives.normalize_markdown(path.read_text(encoding="utf-8"))
    try:
        enabled, _, body = directives.parse_fragment(raw)
    except directives.DirectiveError as exc:
        raise SettingsError(f"{label}: {exc}") from exc
    return enabled, body.strip()


def resolve_about_user(fleet_repo: Path, host: str) -> tuple[str, str]:
    """Resolve ``aboutUser`` with strict replace-only semantics (no merge).

    Returns ``(text, source)`` where ``source`` is ``"host"``, ``"fleet"``,
    ``"host_clear"``, or ``"none"``. Disabled files are ignored so the lower
    layer remains active.
    """
    slug = _require_host_slug(host)
    repo = Path(fleet_repo)
    reject_symlink_chain(repo)
    host_entry = _read_optional_markdown_fragment(
        repo / "hosts" / slug / "about-user.md",
        label=f"hosts/{slug}/about-user.md",
        stop_at=repo,
    )
    if host_entry is not None and host_entry[0]:
        cleaned = _validate_shared_text(host_entry[1], f"hosts/{slug}/about-user.md")
        return cleaned, ("host" if cleaned else "host_clear")

    fleet_entry = _read_optional_markdown_fragment(
        repo / "settings" / "about-user.md",
        label="settings/about-user.md",
        stop_at=repo,
    )
    if fleet_entry is not None and fleet_entry[0]:
        cleaned = _validate_shared_text(fleet_entry[1], "settings/about-user.md")
        return cleaned, ("fleet" if cleaned else "none")
    return "", "none"


def shared_instructions_sha256(payload: Mapping[str, object]) -> str:
    canonical = json.dumps(
        {
            "version": 1,
            "enabled": bool(payload.get("enabled")),
            "aboutUser": str(payload.get("aboutUser") or ""),
            "rules": str(payload.get("rules") or ""),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return _sha256_text(canonical)


def compose_shared_instructions(fleet_repo: Path, host: str) -> tuple[dict[str, object], dict[str, object]]:
    """Compose ``openbot-server-shared-instructions-v1.json`` and metadata for ``host``."""
    slug = _require_host_slug(host)
    repo = Path(fleet_repo)
    reject_symlink_chain(repo)
    about_user, about_source = resolve_about_user(repo, slug)
    try:
        raw_rules, entries = directives.compose_layered_directives(
            [
                ("fleet", repo / "directives"),
                ("host", repo / "hosts" / slug / "directives"),
            ]
        )
    except directives.DirectiveError as exc:
        raise SettingsError(str(exc)) from exc
    rules = _validate_shared_text(raw_rules, f"shared_instructions.rules[{slug}]")
    payload: dict[str, object] = {
        "version": 1,
        "enabled": bool(about_user or rules),
        "aboutUser": about_user,
        "rules": rules,
    }
    meta: dict[str, object] = {
        "about_user_source": about_source,
        "about_user_utf16": directives.utf16_len(about_user),
        "rules_utf16": directives.utf16_len(rules),
        "max_utf16": SHARED_INSTRUCTIONS_MAX_UTF16,
        "sha256": shared_instructions_sha256(payload),
        "entries": entries,
    }
    return payload, meta


def read_approval_automation_with_migration(openbot_config: Path) -> dict[str, object] | None:
    """Read approval-automation v3, migrating legacy v2/v1 files without losing overrides."""
    cfg = Path(openbot_config)
    v3_path = cfg / APPROVAL_AUTOMATION_V3_FILE
    if v3_path.exists() or v3_path.is_symlink():
        data = _read_json_dict(v3_path, label=APPROVAL_AUTOMATION_V3_FILE, stop_at=cfg)
        if data.get("version") == 3 and isinstance(data.get("defaultAutoApprove"), bool):
            overrides = data.get("autoApproveOverrides")
            clean_overrides = dict(overrides) if isinstance(overrides, dict) else {}
            return {
                "version": 3,
                "defaultAutoApprove": data["defaultAutoApprove"],
                "autoApproveOverrides": clean_overrides,
            }
        return {"version": 3, "defaultAutoApprove": False, "autoApproveOverrides": {}}

    v2_path = cfg / APPROVAL_AUTOMATION_V2_FILE
    if v2_path.exists() or v2_path.is_symlink():
        data = _read_json_dict(v2_path, label=APPROVAL_AUTOMATION_V2_FILE, stop_at=cfg)
        if data.get("version") == 2 and isinstance(data.get("turbo"), bool):
            if data["turbo"]:
                return {"version": 3, "defaultAutoApprove": True, "autoApproveOverrides": {}}
            default_flag = bool(data.get("defaultAutoApprove", False))
            raw_overrides = data.get("autoApproveOverrides")
            clean_overrides = dict(raw_overrides) if isinstance(raw_overrides, dict) else {}
            return {
                "version": 3,
                "defaultAutoApprove": default_flag,
                "autoApproveOverrides": clean_overrides,
            }

    v1_path = cfg / APPROVAL_AUTOMATION_V1_FILE
    if v1_path.exists() or v1_path.is_symlink():
        data = _read_json_dict(v1_path, label=APPROVAL_AUTOMATION_V1_FILE, stop_at=cfg)
        if data.get("version") == 1 and isinstance(data.get("turbo"), bool):
            if data["turbo"]:
                return {"version": 3, "defaultAutoApprove": True, "autoApproveOverrides": {}}
            ids = data.get("autoApproveAgentIds")
            if isinstance(ids, list) and all(isinstance(item, str) for item in ids):
                return {
                    "version": 3,
                    "defaultAutoApprove": False,
                    "autoApproveOverrides": {item: True for item in ids},
                }
    return None


def read_live_settings_files(openbot_config: Path) -> dict[str, dict[str, object]]:
    """Read existing managed OpenBot settings JSON files (including approval v2/v1 migration)."""
    cfg = Path(openbot_config)
    reject_symlink_chain(cfg)
    result: dict[str, dict[str, object]] = {}
    for filename in sorted(ALLOWED_FILE_VERSIONS):
        if filename == APPROVAL_AUTOMATION_V3_FILE:
            migrated = read_approval_automation_with_migration(cfg)
            if migrated is not None:
                result[filename] = migrated
            continue
        target = cfg / filename
        if not target.exists() and not target.is_symlink():
            continue
        result[filename] = _read_json_dict(target, label=filename, stop_at=cfg)
    return result


def extract_capturable_settings(openbot_config: Path) -> dict[str, object]:
    """Read live host settings into a clean ``settings.json`` document.

    Explicitly excludes host-local IDs such as ``autoApproveOverrides``.
    """
    live = read_live_settings_files(openbot_config)
    flat: dict[str, object] = {}
    for spec in SETTING_SPECS:
        doc = live.get(spec.filename)
        if doc is None:
            continue
        if doc.get("version") != spec.version:
            continue
        if spec.upstream_key not in doc:
            continue
        value = doc[spec.upstream_key]
        if spec.validator(value) is None:
            flat[spec.logical_path] = value
    return unflatten_settings(flat)


def render_target_files(
    effective_settings: Mapping[str, object],
    shared_instructions: Mapping[str, object] | None,
    existing_files: Mapping[str, Mapping[str, object]],
) -> dict[str, dict[str, object]]:
    """Compute final OpenBot JSON file payloads while preserving unmanaged fields."""
    flat = flatten_settings(effective_settings)
    targets: dict[str, dict[str, object]] = {}

    grouped: dict[str, list[tuple[SettingSpec, object]]] = {}
    for path, value in flat.items():
        spec = SPECS_BY_PATH[path]
        err = spec.validator(value)
        if err is not None:
            raise SettingsError(f"invalid setting {spec.logical_path}: {err}")
        grouped.setdefault(spec.filename, []).append((spec, value))

    for filename, items in sorted(grouped.items()):
        version = ALLOWED_FILE_VERSIONS[filename]
        base: dict[str, object] = dict(existing_files.get(filename, {}))
        base["version"] = version
        if filename == APPROVAL_AUTOMATION_V3_FILE:
            raw_overrides = base.get("autoApproveOverrides")
            base["autoApproveOverrides"] = dict(raw_overrides) if isinstance(raw_overrides, dict) else {}
        for spec, value in items:
            base[spec.upstream_key] = value
        targets[filename] = base

    if shared_instructions is not None:
        about_user = _validate_shared_text(str(shared_instructions.get("aboutUser") or ""), "shared_instructions.aboutUser")
        rules = _validate_shared_text(str(shared_instructions.get("rules") or ""), "shared_instructions.rules")
        targets[SHARED_INSTRUCTIONS_FILE] = {
            "version": 1,
            "enabled": bool(about_user or rules),
            "aboutUser": about_user,
            "rules": rules,
        }

    return targets


def _validate_target_file_payload(filename: str, payload: object) -> dict[str, object]:
    if filename not in ALLOWED_FILE_VERSIONS:
        raise SettingsError(f"disallowed settings filename: {filename!r}")
    if not isinstance(payload, dict):
        raise SettingsError(f"{filename}: payload must be a JSON object")
    expected_version = ALLOWED_FILE_VERSIONS[filename]
    if not _is_strict_int(payload.get("version")) or payload.get("version") != expected_version:
        raise SettingsError(f"{filename}: expected version {expected_version}")

    if filename == SHARED_INSTRUCTIONS_FILE:
        if not isinstance(payload.get("enabled"), bool):
            raise SettingsError(f"{filename}: enabled must be a boolean")
        if not isinstance(payload.get("aboutUser"), str) or not isinstance(payload.get("rules"), str):
            raise SettingsError(f"{filename}: aboutUser and rules must be strings")
        _validate_shared_text(payload["aboutUser"], f"{filename}.aboutUser")
        _validate_shared_text(payload["rules"], f"{filename}.rules")
        return dict(payload)

    specs = {spec.upstream_key: spec for spec in SPECS_BY_FILE[filename]}
    for key, value in payload.items():
        if key == "version":
            continue
        if filename == APPROVAL_AUTOMATION_V3_FILE and key == "autoApproveOverrides":
            if not isinstance(value, dict) or not all(
                isinstance(k, str) and isinstance(v, bool) for k, v in value.items()
            ):
                raise SettingsError(f"{filename}: autoApproveOverrides must map strings to booleans")
            continue
        if key not in specs:
            raise SettingsError(f"{filename}: unknown field {key!r}")
        err = specs[key].validator(value)
        if err is not None:
            raise SettingsError(f"{filename}: {key} {err}")
    return dict(payload)


def diff_settings_files(
    desired_files: Mapping[str, Mapping[str, object]],
    live_files: Mapping[str, Mapping[str, object]],
) -> list[dict[str, object]]:
    """Return idempotent per-file diff entries with ``security_sensitive`` flags."""
    changes: list[dict[str, object]] = []
    for filename in sorted(desired_files):
        desired = dict(desired_files[filename])
        live = dict(live_files[filename]) if filename in live_files else None
        if live == desired:
            continue
        sensitive_fields: list[str] = []
        for spec in SPECS_BY_FILE.get(filename, ()):
            if not spec.security_sensitive:
                continue
            live_val = live.get(spec.upstream_key) if live is not None else object()
            if spec.upstream_key in desired and desired[spec.upstream_key] != live_val:
                sensitive_fields.append(spec.logical_path)
        changes.append(
            {
                "filename": filename,
                "action": "create" if live is None else "update",
                "security_sensitive": bool(sensitive_fields),
                "sensitive_fields": sensitive_fields,
                "current": live,
                "desired": desired,
            }
        )
    return changes


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _probe_loopback_url(url: str, timeout: float = 0.75) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def detect_openbot_running(openbot_config: Path) -> dict[str, object]:
    """Conservative liveness probe without trusting stale run-marker files alone."""
    cfg = Path(openbot_config)
    signals: list[str] = []
    auto_url = cfg / "automation" / "url"
    if auto_url.is_file() and not auto_url.is_symlink():
        try:
            url = auto_url.read_text(encoding="utf-8").strip()
            if url and _probe_loopback_url(url):
                signals.append("automation_listener")
        except OSError:
            pass
    for pid_candidate in (cfg / "openbot.pid", cfg.parent / "openbot.pid"):
        if pid_candidate.is_file() and not pid_candidate.is_symlink():
            try:
                pid = int(pid_candidate.read_text(encoding="utf-8").strip())
                if _pid_alive(pid):
                    signals.append("pid_alive")
            except (OSError, ValueError):
                pass
    if signals:
        return {"running": True, "certain": True, "signals": signals}
    return {"running": False, "certain": False, "signals": []}


@contextlib.contextmanager
def _settings_lock(openbot_config: Path) -> Iterator[None]:
    cfg = Path(openbot_config)
    reject_symlink_chain(cfg)
    cfg.mkdir(parents=True, exist_ok=True)
    lock_path = cfg / LOCK_FILE
    if lock_path.is_symlink():
        raise SettingsError(f"lock file must not be a symlink: {lock_path}")
    flags = os.O_WRONLY | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(lock_path), flags, 0o600)
    locked = False
    try:
        try:
            import fcntl  # type: ignore[import-not-found]

            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        except (ImportError, OSError):
            locked = False
        yield
    finally:
        if locked:
            try:
                import fcntl  # type: ignore[import-not-found]

                fcntl.flock(fd, fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass
        os.close(fd)


def _prune_backups(backup_root: Path, keep: int = MAX_BACKUPS) -> None:
    if not backup_root.is_dir():
        return
    dirs = sorted(
        (p for p in backup_root.iterdir() if p.is_dir() and not p.is_symlink()),
        key=lambda p: p.name,
    )
    for stale in dirs[:-keep] if keep > 0 else dirs:
        files.remove_tree(stale)


def _create_backup(openbot_config: Path, filenames: list[str], *, stamp: str | None = None) -> Path | None:
    existing = [name for name in filenames if (openbot_config / name).is_file()]
    if not existing:
        return None
    backup_root = openbot_config / BACKUPS_DIRNAME
    reject_symlink_chain(backup_root, stop_at=openbot_config)
    backup_root.mkdir(parents=True, exist_ok=True)
    files.guarded_chmod(backup_root, 0o700)
    base_stamp = stamp or _utc_stamp()
    backup_dir = backup_root / base_stamp
    counter = 1
    while backup_dir.exists():
        backup_dir = backup_root / f"{base_stamp}-{counter}"
        counter += 1
    backup_dir.mkdir(parents=True, exist_ok=False)
    files.guarded_chmod(backup_dir, 0o700)
    manifest: dict[str, object] = {"created_at": base_stamp, "files": {}}
    manifest_files: dict[str, str] = {}
    for name in sorted(existing):
        src = openbot_config / name
        reject_symlink_chain(src, stop_at=openbot_config)
        data = src.read_bytes()
        dst = backup_dir / name
        files.atomic_write_text(dst, data.decode("utf-8"), private=True)
        manifest_files[name] = _sha256_bytes(data)
    manifest["files"] = manifest_files
    files.atomic_write_json(backup_dir / STAGED_MANIFEST_FILE, manifest, private=True)
    _prune_backups(backup_root)
    return backup_dir


def write_applied_shared_marker(openbot_config: Path, shared_payload: Mapping[str, object]) -> Path:
    marker_path = Path(openbot_config) / APPLIED_MARKER_FILE
    reject_symlink_chain(marker_path, stop_at=Path(openbot_config))
    marker = {
        "schema": 1,
        "sha256": shared_instructions_sha256(shared_payload),
        "enabled": bool(shared_payload.get("enabled")),
        "applied_at": _utc_stamp(),
    }
    return files.atomic_write_json(marker_path, marker, private=True)


def is_shared_instructions_applied(openbot_config: Path, expected_sha256: str) -> bool:
    """Return True when the applied marker matches ``expected_sha256``."""
    cfg = Path(openbot_config)
    marker_path = cfg / APPLIED_MARKER_FILE
    if not marker_path.exists() and not marker_path.is_symlink():
        return False
    try:
        marker = _read_json_dict(marker_path, label=APPLIED_MARKER_FILE, stop_at=cfg)
    except SettingsError:
        return False
    return marker.get("schema") == 1 and marker.get("sha256") == expected_sha256


def apply_settings_files(
    openbot_config: Path,
    target_files: Mapping[str, Mapping[str, object]],
    *,
    dry_run: bool = False,
    backup: bool = True,
) -> dict[str, object]:
    """Validate and atomically write ``target_files`` into ``openbot_config``."""
    cfg = Path(openbot_config)
    reject_symlink_chain(cfg)
    validated = {
        name: _validate_target_file_payload(name, payload)
        for name, payload in sorted(target_files.items())
    }
    live = read_live_settings_files(cfg) if cfg.exists() else {}
    changes = diff_settings_files(validated, live)
    if dry_run:
        return {
            "dry_run": True,
            "changed": bool(changes),
            "changes": changes,
            "backup_dir": None,
        }
    with _settings_lock(cfg):
        live_locked = read_live_settings_files(cfg)
        changes_locked = diff_settings_files(validated, live_locked)
        backup_dir: Path | None = None
        if changes_locked:
            changed_names = [str(item["filename"]) for item in changes_locked]
            if backup:
                backup_dir = _create_backup(cfg, changed_names)
            for name in changed_names:
                dest = cfg / name
                reject_symlink_chain(dest, stop_at=cfg)
                files.atomic_write_json(dest, validated[name], private=True)
        if SHARED_INSTRUCTIONS_FILE in validated:
            write_applied_shared_marker(cfg, validated[SHARED_INSTRUCTIONS_FILE])
    return {
        "dry_run": False,
        "changed": bool(changes_locked),
        "changes": changes_locked,
        "backup_dir": str(backup_dir) if backup_dir is not None else None,
    }


def stage_settings(
    stage_dir: Path,
    target_files: Mapping[str, Mapping[str, object]],
    *,
    shared_meta: Mapping[str, object] | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Stage flat, SHA-256-manifested OpenBot settings JSON files for next startup."""
    sdir = Path(stage_dir)
    reject_symlink_chain(sdir)
    validated = {
        name: _validate_target_file_payload(name, payload)
        for name, payload in sorted(target_files.items())
    }
    digests: dict[str, str] = {}
    rendered_bytes: dict[str, bytes] = {}
    for name, payload in validated.items():
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        raw = text.encode("utf-8")
        if len(raw) > MAX_STAGED_FILE_BYTES:
            raise SettingsError(f"staged file {name} exceeds {MAX_STAGED_FILE_BYTES} bytes")
        digests[name] = _sha256_bytes(raw)
        rendered_bytes[name] = raw

    manifest: dict[str, object] = {
        "schema": STAGED_SCHEMA_VERSION,
        "created_at": _utc_stamp(),
        "files": digests,
    }
    if shared_meta is not None and "sha256" in shared_meta:
        manifest["shared_instructions_sha256"] = str(shared_meta["sha256"])

    if dry_run:
        return {
            "dry_run": True,
            "stage_dir": str(sdir),
            "files": sorted(validated),
            "manifest": manifest,
        }

    if sdir.exists():
        files.remove_tree(sdir)
    sdir.mkdir(parents=True, exist_ok=True)
    files.guarded_chmod(sdir, 0o700)
    for name, raw in rendered_bytes.items():
        files.atomic_write_text(sdir / name, raw.decode("utf-8"), private=True)
    files.atomic_write_json(sdir / STAGED_MANIFEST_FILE, manifest, private=True)
    return {
        "dry_run": False,
        "stage_dir": str(sdir),
        "files": sorted(validated),
        "manifest": manifest,
    }


def _move_bundle(stage_dir: Path, bucket: str, suffix: str) -> Path:
    dest_root = stage_dir.parent / bucket
    reject_symlink_chain(dest_root, stop_at=stage_dir.parent)
    dest_root.mkdir(parents=True, exist_ok=True)
    files.guarded_chmod(dest_root, 0o700)
    dest = dest_root / suffix
    counter = 1
    while dest.exists():
        dest = dest_root / f"{suffix}-{counter}"
        counter += 1
    shutil.move(str(stage_dir), str(dest))
    return dest


def apply_staged_settings(
    stage_dir: Path,
    openbot_config: Path,
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    """Validate all staged files before writing; archive to ``applied/`` or ``failed/``."""
    sdir = Path(stage_dir)
    cfg = Path(openbot_config)
    if not sdir.exists() and not sdir.is_symlink():
        return {"status": "empty", "applied": False, "files": [], "backup_dir": None}
    reject_symlink_chain(sdir)
    reject_symlink_chain(cfg)

    stamp = _utc_stamp()
    if sdir.is_symlink():
        raise SettingsError(f"staged directory must not be a symlink: {sdir}")
    try:
        manifest = _read_json_dict(sdir / STAGED_MANIFEST_FILE, label=STAGED_MANIFEST_FILE, stop_at=sdir)
        if manifest.get("schema") != STAGED_SCHEMA_VERSION:
            raise SettingsError("unsupported staged manifest schema version")
        file_map = manifest.get("files")
        if not isinstance(file_map, dict) or not file_map:
            raise SettingsError("staged manifest has no files")

        # Validate every file before touching any live target file.
        validated_targets: dict[str, dict[str, object]] = {}
        for name, expected_hash in sorted(file_map.items()):
            if not isinstance(name, str) or "/" in name or "\\" in name or ".." in name:
                raise SettingsError(f"invalid staged filename: {name!r}")
            if not isinstance(expected_hash, str):
                raise SettingsError(f"invalid sha256 entry for {name!r}")
            if name not in ALLOWED_FILE_VERSIONS:
                raise SettingsError(f"disallowed staged filename: {name!r}")
            fpath = sdir / name
            reject_symlink_chain(fpath, stop_at=sdir)
            if not fpath.is_file():
                raise SettingsError(f"missing staged file: {name}")
            raw = fpath.read_bytes()
            if len(raw) > MAX_STAGED_FILE_BYTES:
                raise SettingsError(f"staged file {name} exceeds size limit")
            actual_hash = _sha256_bytes(raw)
            if actual_hash != expected_hash:
                raise SettingsError(f"sha256 mismatch for staged file {name}")
            payload = json.loads(raw.decode("utf-8"))
            validated_targets[name] = _validate_target_file_payload(name, payload)
    except (SettingsError, OSError, ValueError) as exc:
        if dry_run:
            return {"status": "invalid", "applied": False, "error": str(exc), "moved_to": None}
        moved = _move_bundle(sdir, "failed", f"{stamp}-invalid")
        return {"status": "failed", "applied": False, "error": str(exc), "moved_to": str(moved)}

    if dry_run:
        result = apply_settings_files(cfg, validated_targets, dry_run=True)
        return {"status": "would_apply", "applied": False, **result}

    result = apply_settings_files(cfg, validated_targets, dry_run=False, backup=True)
    moved = _move_bundle(sdir, "applied", stamp)
    return {"status": "applied", "applied": True, "moved_to": str(moved), **result}


def list_backups(openbot_config: Path) -> list[str]:
    backup_root = Path(openbot_config) / BACKUPS_DIRNAME
    if not backup_root.is_dir() or backup_root.is_symlink():
        return []
    return sorted(
        (p.name for p in backup_root.iterdir() if p.is_dir() and not p.is_symlink()),
        reverse=True,
    )


def rollback_settings(
    openbot_config: Path,
    backup_id: str = "latest",
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    """Restore backed-up settings files atomically under lock."""
    cfg = Path(openbot_config)
    reject_symlink_chain(cfg)
    available = list_backups(cfg)
    if not available:
        raise SettingsError("no settings backups found")
    chosen = available[0] if backup_id == "latest" else backup_id
    if "/" in chosen or "\\" in chosen or ".." in chosen or chosen not in available:
        raise SettingsError(f"backup not found: {backup_id!r}")
    bdir = cfg / BACKUPS_DIRNAME / chosen
    reject_symlink_chain(bdir, stop_at=cfg)
    manifest = _read_json_dict(bdir / STAGED_MANIFEST_FILE, label=STAGED_MANIFEST_FILE, stop_at=bdir)
    file_map = manifest.get("files")
    if not isinstance(file_map, dict) or not file_map:
        raise SettingsError("backup manifest has no files")

    restored: dict[str, dict[str, object]] = {}
    for name, expected_hash in sorted(file_map.items()):
        if not isinstance(name, str) or name not in ALLOWED_FILE_VERSIONS:
            raise SettingsError(f"disallowed backup filename: {name!r}")
        fpath = bdir / name
        reject_symlink_chain(fpath, stop_at=bdir)
        raw = fpath.read_bytes()
        if _sha256_bytes(raw) != expected_hash:
            raise SettingsError(f"backup sha256 mismatch for {name}")
        restored[name] = _validate_target_file_payload(name, json.loads(raw.decode("utf-8")))

    if dry_run:
        return {"dry_run": True, "backup_id": chosen, "files": sorted(restored)}

    with _settings_lock(cfg):
        for name, payload in restored.items():
            dest = cfg / name
            reject_symlink_chain(dest, stop_at=cfg)
            files.atomic_write_json(dest, payload, private=True)
        if SHARED_INSTRUCTIONS_FILE in restored:
            write_applied_shared_marker(cfg, restored[SHARED_INSTRUCTIONS_FILE])
    return {"dry_run": False, "backup_id": chosen, "files": sorted(restored)}
