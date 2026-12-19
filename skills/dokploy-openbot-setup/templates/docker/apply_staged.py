#!/usr/bin/env python3
"""Standalone, read-only container boot runner for staged OpenBot settings.

Baked into the image layer (owned by root) so container entrypoints never
execute Python code from agent-writable shared volumes. Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment,misc]

SHARED_INSTRUCTIONS_FILE = "openbot-server-shared-instructions-v1.json"
SHARED_INSTRUCTIONS_MAX_UTF16 = 8_000
APPROVAL_AUTOMATION_V3_FILE = "openbot-approval-automation-v3.json"
APPLIED_MARKER_FILE = ".fleet-shared-instructions-applied.json"
BACKUPS_DIRNAME = ".fleet-backups"
MAX_BACKUPS = 5
STAGED_MANIFEST_FILE = "manifest.json"
STAGED_SCHEMA_VERSION = 1
MAX_STAGED_FILE_BYTES = 256 * 1024

ALLOWED_FILE_VERSIONS: dict[str, int] = {
    SHARED_INSTRUCTIONS_FILE: 1,
    "openbot-agent-defaults-v1.json": 1,
    APPROVAL_AUTOMATION_V3_FILE: 3,
    "openbot-host-agent-limit-v1.json": 1,
    "openbot-host-turn-limits-v1.json": 1,
    "openbot-agent-memory-limit-v1.json": 1,
    "openbot-update-preference-v1.json": 1,
    "openbot-server-timezone-v1.json": 1,
    "openbot-busy-message-mode-v1.json": 1,
    "openbot-skill-learning-v1.json": 1,
    "openbot-memory-review-v1.json": 1,
    "openbot-server-personality-v1.json": 1,
    "openbot-remote-control-policy-v1.json": 1,
}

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


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _in_enum(value: object, allowed: tuple[object, ...]) -> bool:
    return any(type(value) is type(item) and value == item for item in allowed)


def _valid_tz(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        return False
    if ZoneInfo is not None:
        try:
            ZoneInfo(value)
            return True
        except ZoneInfoNotFoundError:
            return os.name == "nt" and bool(IANA_FALLBACK_RE.match(value))
    return bool(IANA_FALLBACK_RE.match(value))


def _check_field(filename: str, key: str, value: object) -> str | None:
    if filename == "openbot-agent-defaults-v1.json":
        if key in ("allowAutomation", "allowNewChat", "quickAcknowledgement", "commitCoAuthor"):
            return None if isinstance(value, bool) else "must be boolean"
        if key == "planStartAfterMs":
            if value is None:
                return None
            if _is_int(value) and 5_000 <= value <= 2_147_483_647 and value % 1_000 == 0:  # type: ignore[operator]
                return None
            return "invalid planStartAfterMs"
        if key == "automationRunsPerHour":
            if _is_int(value) and 1 <= value <= 10_000:  # type: ignore[operator]
                return None
            return "invalid automationRunsPerHour"
    elif filename == APPROVAL_AUTOMATION_V3_FILE:
        if key == "defaultAutoApprove":
            return None if isinstance(value, bool) else "must be boolean"
        if key == "autoApproveOverrides":
            if isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, bool) for k, v in value.items()):
                return None
            return "invalid autoApproveOverrides"
    elif filename == "openbot-host-agent-limit-v1.json" and key == "limit":
        return None if (value is None or (_is_int(value) and 1 <= value <= 500)) else "invalid limit"  # type: ignore[operator]
    elif filename == "openbot-host-turn-limits-v1.json":
        if key == "turnLimit":
            if value is None or value == "unlimited" or (_is_int(value) and 1 <= value <= 128):  # type: ignore[operator]
                return None
            return "invalid turnLimit"
        if key == "agentTaskLimit":
            if value is None or (_is_int(value) and 1 <= value <= 64):  # type: ignore[operator]
                return None
            return "invalid agentTaskLimit"
    elif filename == "openbot-agent-memory-limit-v1.json" and key == "limit":
        return None if _in_enum(value, (64, 128, 256, 512)) else "invalid memory limit"
    elif filename == "openbot-update-preference-v1.json" and key in (
        "autoDownload",
        "allowRemoteUpdates",
        "autoInstall",
        "earlyAccess",
    ):
        return None if isinstance(value, bool) else "must be boolean"
    elif filename == "openbot-server-timezone-v1.json" and key == "timezone":
        return None if _valid_tz(value) else "invalid timezone"
    elif filename == "openbot-busy-message-mode-v1.json" and key == "mode":
        return None if _in_enum(value, ("queue", "steer")) else "invalid mode"
    elif filename == "openbot-skill-learning-v1.json" and key == "mode":
        return None if _in_enum(value, ("automatic", "ask", "off")) else "invalid mode"
    elif filename == "openbot-memory-review-v1.json" and key == "interval":
        return None if _in_enum(value, (0, 10, 20, 40)) else "invalid interval"
    elif filename == "openbot-server-personality-v1.json" and key == "responseStyle":
        return None if _in_enum(value, ("natural", "classic")) else "invalid responseStyle"
    elif filename == "openbot-remote-control-policy-v1.json":
        if key == "access":
            return None if _in_enum(value, ("owner", "admins", "members")) else "invalid access"
        if key == "askOnHost":
            return None if isinstance(value, bool) else "must be boolean"
    return f"unknown field {key!r}"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _reject_symlink_chain(path: Path, *, stop_at: Path | None = None) -> None:
    raw = Path(os.path.abspath(str(path)))
    if stop_at is None:
        if raw.is_symlink():
            raise ValueError(f"symlink rejected: {raw}")
        return
    stop = Path(os.path.abspath(str(stop_at)))
    current = raw
    while True:
        if current.is_symlink():
            raise ValueError(f"symlink rejected: {current}")
        if current == stop or current.parent == current:
            break
        current = current.parent


def _atomic_write_private(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, target)
        if os.name == "posix":
            os.chmod(target, 0o600)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _validate_payload(filename: str, payload: object) -> dict[str, object]:
    if filename not in ALLOWED_FILE_VERSIONS:
        raise ValueError(f"disallowed file {filename!r}")
    if not isinstance(payload, dict):
        raise ValueError(f"{filename} must be an object")
    expected_version = ALLOWED_FILE_VERSIONS[filename]
    if not _is_int(payload.get("version")) or payload.get("version") != expected_version:
        raise ValueError(f"{filename} expected version {expected_version}")
    if filename == SHARED_INSTRUCTIONS_FILE:
        if not isinstance(payload.get("enabled"), bool):
            raise ValueError("enabled must be boolean")
        for key in ("aboutUser", "rules"):
            text = payload.get(key)
            if not isinstance(text, str):
                raise ValueError(f"{key} must be string")
            if _utf16_len(text) > SHARED_INSTRUCTIONS_MAX_UTF16:
                raise ValueError(f"{key} exceeds {SHARED_INSTRUCTIONS_MAX_UTF16} UTF-16 units")
            lowered = text.lower()
            for tag in XML_RESERVED_TAGS:
                if tag in lowered:
                    raise ValueError(f"{key} contains reserved tag {tag!r}")
        return dict(payload)
    for key, value in payload.items():
        if key == "version":
            continue
        err = _check_field(filename, key, value)
        if err is not None:
            raise ValueError(f"{filename}: {key} {err}")
    return dict(payload)


def _move_bundle(stage_dir: Path, bucket: str, suffix: str) -> Path:
    dest_root = stage_dir.parent / bucket
    _reject_symlink_chain(dest_root, stop_at=stage_dir.parent)
    dest_root.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(dest_root, 0o700)
    dest = dest_root / suffix
    counter = 1
    while dest.exists():
        dest = dest_root / f"{suffix}-{counter}"
        counter += 1
    shutil.move(str(stage_dir), str(dest))
    return dest


def _create_backup(cfg: Path, names: list[str], stamp: str) -> None:
    existing = [name for name in names if (cfg / name).is_file()]
    if not existing:
        return
    broot = cfg / BACKUPS_DIRNAME
    _reject_symlink_chain(broot, stop_at=cfg)
    broot.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(broot, 0o700)
    bdir = broot / stamp
    counter = 1
    while bdir.exists():
        bdir = broot / f"{stamp}-{counter}"
        counter += 1
    bdir.mkdir(parents=True, exist_ok=False)
    if os.name == "posix":
        os.chmod(bdir, 0o700)
    manifest_files: dict[str, str] = {}
    for name in sorted(existing):
        src = cfg / name
        _reject_symlink_chain(src, stop_at=cfg)
        raw = src.read_bytes()
        _atomic_write_private(bdir / name, raw)
        manifest_files[name] = _sha256_bytes(raw)
    manifest_raw = (json.dumps({"created_at": stamp, "files": manifest_files}, indent=2) + "\n").encode("utf-8")
    _atomic_write_private(bdir / STAGED_MANIFEST_FILE, manifest_raw)
    dirs = sorted((p for p in broot.iterdir() if p.is_dir() and not p.is_symlink()), key=lambda p: p.name)
    for stale in dirs[:-MAX_BACKUPS]:
        shutil.rmtree(stale, ignore_errors=True)


def _write_shared_marker(cfg: Path, payload: dict[str, object], stamp: str) -> None:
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
    ).encode("utf-8")
    marker = {
        "schema": 1,
        "sha256": _sha256_bytes(canonical),
        "enabled": bool(payload.get("enabled")),
        "applied_at": stamp,
    }
    raw = (json.dumps(marker, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_private(cfg / APPLIED_MARKER_FILE, raw)


def apply_staged(stage_dir: Path, openbot_config: Path) -> int:
    if not stage_dir.exists() and not stage_dir.is_symlink():
        return 0
    _reject_symlink_chain(stage_dir)
    _reject_symlink_chain(openbot_config)
    stamp = _utc_stamp()
    try:
        manifest_path = stage_dir / STAGED_MANIFEST_FILE
        _reject_symlink_chain(manifest_path, stop_at=stage_dir)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("schema") != STAGED_SCHEMA_VERSION:
            raise ValueError("unsupported staged manifest schema")
        file_map = manifest.get("files")
        if not isinstance(file_map, dict) or not file_map:
            raise ValueError("empty staged manifest")
        validated: dict[str, dict[str, object]] = {}
        for name, expected_hash in sorted(file_map.items()):
            if not isinstance(name, str) or "/" in name or "\\" in name or ".." in name:
                raise ValueError(f"invalid staged filename {name!r}")
            if not isinstance(expected_hash, str) or name not in ALLOWED_FILE_VERSIONS:
                raise ValueError(f"disallowed staged entry {name!r}")
            fpath = stage_dir / name
            _reject_symlink_chain(fpath, stop_at=stage_dir)
            raw = fpath.read_bytes()
            if len(raw) > MAX_STAGED_FILE_BYTES:
                raise ValueError(f"{name} exceeds size cap")
            if _sha256_bytes(raw) != expected_hash:
                raise ValueError(f"sha256 mismatch for {name}")
            validated[name] = _validate_payload(name, json.loads(raw.decode("utf-8")))
    except Exception as exc:
        moved = _move_bundle(stage_dir, "failed", f"{stamp}-invalid")
        print(f"[warn] staged settings rejected ({exc}); quarantined at {moved}", file=sys.stderr)
        return 1

    openbot_config.mkdir(parents=True, exist_ok=True)
    _create_backup(openbot_config, sorted(validated), stamp)
    for name, payload in sorted(validated.items()):
        dest = openbot_config / name
        _reject_symlink_chain(dest, stop_at=openbot_config)
        raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        _atomic_write_private(dest, raw)
    if SHARED_INSTRUCTIONS_FILE in validated:
        _write_shared_marker(openbot_config, validated[SHARED_INSTRUCTIONS_FILE], stamp)
    moved = _move_bundle(stage_dir, "applied", stamp)
    print(f"[info] applied {len(validated)} staged settings file(s); archived at {moved}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply staged OpenBot settings before startup.")
    parser.add_argument("--stage-dir", required=True)
    parser.add_argument("--openbot-config", required=True)
    args = parser.parse_args()
    return apply_staged(Path(args.stage_dir), Path(args.openbot_config))


if __name__ == "__main__":
    raise SystemExit(main())
