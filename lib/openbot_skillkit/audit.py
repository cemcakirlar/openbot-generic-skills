"""Append-only, secret-redacted JSONL audit log for OpenBot skill and bootstrap CLIs.

Records command metadata under ``<Shared>/openbot-config/logs/audit.jsonl`` with
guarded private permissions and simple size-based rotation (active + 2 backups
= 3 files max). Never records full stdout/stderr and fails open so logging
issues never break skill execution. Stdlib only.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import console, files, paths, security

LOG_DIR_NAME = "logs"
LOG_FILE_NAME = "audit.jsonl"
MAX_LOG_BYTES = 5 * 1024 * 1024
MAX_BACKUP_FILES = 2
MAX_ARG_CHARS = 120
MAX_ARGS = 30
MAX_ERROR_CHARS = 200
ENV_AUDIT_LOG = "OPENBOT_AUDIT_LOG"

SKIP_COMMANDS = frozenset({"selftest", "describe", "catalog", "audit", "help"})

_SENSITIVE_FLAG_RE = re.compile(
    r"(?i)(?:^|[-_])(?:token|secret|password|passwd|pass|pwd|api[-_]?key|apikey|"
    r"auth|credential|private[-_]?key|access[-_]?key|cookie|session|header|claim|key)(?:$|[-_])"
)
_NON_VALUE_FLAG_SUFFIX_RE = re.compile(r"(?i)-(?:stdin|env)$")
_EMBEDDED_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+:[^/\s@]+@)")
_SENSITIVE_QUERY_PARAM_RE = re.compile(
    r"(?i)([?&](?:token|api[-_]?key|apikey|key|password|passwd|pass|secret|auth|claim)=)([^&#\s]+)"
)
_DURATION_RE = re.compile(r"^(\d+)([smhd])$")
_REDACTED = "[REDACTED]"
_AUDIT_META_ATTR = "_openbot_audit_meta"
_MAX_META_DEPTH = 4
_MAX_META_ITEMS = 30


def _is_disabled() -> bool:
    raw = os.environ.get(ENV_AUDIT_LOG, "").strip().lower()
    return raw in ("0", "false", "no", "off")


def audit_log_path(shared_root: str | os.PathLike[str] | None = None) -> Path:
    """Return ``<Shared>/openbot-config/logs/audit.jsonl`` for this host."""
    return paths.config_home(shared_root) / LOG_DIR_NAME / LOG_FILE_NAME


def _is_sensitive_value_flag(flag: str) -> bool:
    name = flag.lstrip("-")
    if not name or _NON_VALUE_FLAG_SUFFIX_RE.search(name):
        return False
    return bool(_SENSITIVE_FLAG_RE.search(name))


def _sanitize_value(value: str, *, max_chars: int = MAX_ARG_CHARS) -> str:
    cleaned = _EMBEDDED_URL_CREDS_RE.sub(r"\1", value)
    cleaned = _SENSITIVE_QUERY_PARAM_RE.sub(rf"\1{_REDACTED}", cleaned)
    redacted = security.redact_line(cleaned)
    if len(redacted) > max_chars:
        limit = max(0, max_chars - 3)
        return redacted[:limit] + "..."
    return redacted


def _sanitize_meta(value: Any, *, depth: int = 0) -> Any:
    if depth >= _MAX_META_DEPTH:
        return _sanitize_value(str(value))
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _sanitize_value(value)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_META_ITEMS:
                break
            out[_sanitize_value(str(key), max_chars=64)] = _sanitize_meta(item, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_sanitize_meta(item, depth=depth + 1) for item in list(value)[:_MAX_META_ITEMS]]
    return _sanitize_value(str(value))


def set_meta(args: Any, values: Mapping[str, Any]) -> None:
    """Attach sanitized non-secret structured metadata to the current audited CLI call."""
    if args is None or not isinstance(values, Mapping):
        return
    current = getattr(args, _AUDIT_META_ATTR, None)
    merged = dict(current) if isinstance(current, dict) else {}
    for key, val in values.items():
        if isinstance(key, str) and key:
            merged[_sanitize_value(key, max_chars=64)] = _sanitize_meta(val)
    try:
        setattr(args, _AUDIT_META_ATTR, merged)
    except AttributeError:
        pass


def redact_argv(argv: Sequence[str]) -> list[str]:
    """Return a secret-redacted, length-bounded copy of CLI arguments."""
    out: list[str] = []
    redact_next = False
    for raw in list(argv)[:MAX_ARGS]:
        item = str(raw)
        if redact_next:
            redact_next = False
            if not item.startswith("-"):
                out.append(_REDACTED)
                continue
        if item == "--":
            out.append(item)
            continue
        if item.startswith("-"):
            if "=" in item:
                flag, val = item.split("=", 1)
                if _is_sensitive_value_flag(flag):
                    out.append(f"{flag}={_REDACTED}")
                else:
                    out.append(f"{flag}={_sanitize_value(val)}")
            else:
                out.append(item)
                if _is_sensitive_value_flag(item):
                    redact_next = True
            continue
        out.append(_sanitize_value(item))
    if len(argv) > MAX_ARGS:
        out.append(f"...(+{len(argv) - MAX_ARGS} args)")
    return out


def detect_agent_id(cwd: Path | None = None) -> str:
    """Return the calling agent folder name when ``cwd`` is inside ``Agents/<agent>/``."""
    try:
        current = (cwd or Path.cwd()).expanduser().resolve()
    except OSError:
        return ""
    for candidate in (current, *current.parents):
        if candidate.parent.name == "Agents" and candidate.name:
            return candidate.name
    return ""


def _status_for_exit(exit_code: int) -> str:
    if exit_code == console.EXIT_OK:
        return "ok"
    if exit_code == console.EXIT_NEEDS_INPUT:
        return "needs_input"
    if exit_code == console.EXIT_DIFF:
        return "diff"
    return "error"


def _rotate_if_needed(
    log_file: Path,
    *,
    max_bytes: int = MAX_LOG_BYTES,
    backups: int = MAX_BACKUP_FILES,
) -> None:
    try:
        if log_file.is_symlink() or not log_file.exists() or log_file.stat().st_size < max_bytes:
            return
    except OSError:
        return
    for index in range(backups, 0, -1):
        target = log_file.with_name(f"{log_file.name}.{index}")
        source = log_file if index == 1 else log_file.with_name(f"{log_file.name}.{index - 1}")
        try:
            if source.is_symlink() or target.is_symlink():
                continue
            if source.exists():
                os.replace(source, target)
        except OSError:
            continue


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        count = os.write(fd, view[written:])
        if count <= 0:
            raise OSError("short write to audit log")
        written += count


def _lock_fd(fd: int) -> bool:
    try:
        import fcntl  # type: ignore[import-not-found]
    except ImportError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return True
    except OSError:
        return False


def _unlock_fd(fd: int) -> None:
    try:
        import fcntl  # type: ignore[import-not-found]
        fcntl.flock(fd, fcntl.LOCK_UN)
    except (ImportError, OSError):
        pass


def _chmod_fd(fd: int, log_file: Path) -> None:
    if hasattr(os, "fchmod"):
        try:
            os.fchmod(fd, 0o600)
            return
        except OSError:
            pass
    files.guarded_chmod(log_file, 0o600)


def append_record(
    record: dict[str, Any],
    *,
    shared_root: str | os.PathLike[str] | None = None,
    max_bytes: int = MAX_LOG_BYTES,
    backups: int = MAX_BACKUP_FILES,
) -> bool:
    """Append one JSONL record to ``audit.jsonl`` fail-open; returns True on success."""
    if _is_disabled():
        return False
    try:
        log_file = audit_log_path(shared_root)
        log_dir = log_file.parent
        config_dir = log_dir.parent
        if config_dir.is_symlink() or log_dir.is_symlink() or log_file.is_symlink():
            return False
        log_dir.mkdir(parents=True, exist_ok=True)
        files.guarded_chmod(log_dir, 0o700)
        line = (json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")

        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        lock_file = log_dir / ".audit.lock"
        if lock_file.is_symlink():
            return False
        lock_fd: int | None = None
        locked = False
        try:
            lock_fd = os.open(str(lock_file), flags, 0o600)
            locked = _lock_fd(lock_fd)
            _rotate_if_needed(log_file, max_bytes=max_bytes, backups=backups)
            fd = os.open(str(log_file), flags, 0o600)
            try:
                _write_all(fd, line)
                _chmod_fd(fd, log_file)
            finally:
                os.close(fd)
        finally:
            if lock_fd is not None:
                if locked:
                    _unlock_fd(lock_fd)
                os.close(lock_fd)
        return True
    except (paths.PathError, OSError, TypeError, ValueError):
        return False


def _now_utc_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def run_audited(skill: str, args: Any, raw_argv: Sequence[str]) -> int:
    """Invoke ``args.func(args)`` and append a redacted audit record for non-meta commands."""
    command = str(getattr(args, "command", "") or "").strip()
    shared_root = getattr(args, "shared_root", None)
    dry_run = bool(getattr(args, "dry_run", False))
    should_log = bool(command) and command not in SKIP_COMMANDS and not _is_disabled()

    started = time.monotonic()
    exit_code = console.EXIT_ERROR
    error_text = ""
    try:
        result = int(args.func(args))
        exit_code = result
        return result
    except SystemExit as exc:
        if exc.code is None:
            exit_code = 0
        elif isinstance(exc.code, int):
            exit_code = exc.code
        else:
            exit_code = console.EXIT_ERROR
            error_text = _sanitize_value(str(exc.code), max_chars=MAX_ERROR_CHARS)
        raise
    except Exception as exc:
        exit_code = console.EXIT_ERROR
        error_text = _sanitize_value(f"{type(exc).__name__}: {exc}", max_chars=MAX_ERROR_CHARS)
        raise
    finally:
        if should_log:
            try:
                record: dict[str, Any] = {
                    "ts": _now_utc_iso(),
                    "skill": skill,
                    "command": command,
                    "argv": redact_argv(raw_argv),
                    "agent": detect_agent_id(),
                    "dry_run": dry_run,
                    "exit_code": exit_code,
                    "status": _status_for_exit(exit_code),
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
                if error_text:
                    record["error"] = error_text
                meta = getattr(args, _AUDIT_META_ATTR, None)
                if isinstance(meta, dict) and meta:
                    record["meta"] = meta
                append_record(record, shared_root=shared_root)
            except Exception:
                pass


def _parse_iso_utc(raw: str) -> dt.datetime | None:
    text = raw.strip()
    if not text:
        return None
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = dt.datetime.fromisoformat(iso)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def parse_since(value: str | None) -> dt.datetime | None:
    """Parse ``30m``/``2h``/``7d``/``60s`` or an ISO-8601 timestamp into UTC datetime."""
    if not value or not value.strip():
        return None
    text = value.strip()
    match = _DURATION_RE.match(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        seconds = amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        return dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds)
    parsed = _parse_iso_utc(text)
    if parsed is None:
        raise ValueError(f"invalid --since value {value!r}; use 30m, 2h, 7d, or ISO-8601")
    return parsed


def _log_files_oldest_first(log_file: Path, *, backups: int = MAX_BACKUP_FILES) -> list[Path]:
    log_dir = log_file.parent
    config_dir = log_dir.parent
    if config_dir.is_symlink() or log_dir.is_symlink():
        return []
    out: list[Path] = []
    for index in range(backups, 0, -1):
        candidate = log_file.with_name(f"{log_file.name}.{index}")
        if candidate.is_file() and not candidate.is_symlink():
            out.append(candidate)
    if log_file.is_file() and not log_file.is_symlink():
        out.append(log_file)
    return out


def _safe_exit_code(value: Any) -> int:
    if isinstance(value, bool):
        return 1
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 1
    return 1


def read_records(
    *,
    shared_root: str | os.PathLike[str] | None = None,
    skill: str | None = None,
    command: str | None = None,
    since: str | None = None,
    limit: int = 50,
    failed_only: bool = False,
) -> tuple[Path, list[dict[str, Any]]]:
    """Read matching audit log records (newest first, capped at ``limit``)."""
    cutoff = parse_since(since)
    log_file = audit_log_path(shared_root)
    if limit <= 0:
        return log_file, []
    entries: list[dict[str, Any]] = []
    for path in _log_files_oldest_first(log_file):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            if skill and item.get("skill") != skill:
                continue
            if command and item.get("command") != command:
                continue
            if failed_only and _safe_exit_code(item.get("exit_code", 0)) == 0:
                continue
            if cutoff is not None:
                raw_ts = item.get("ts")
                entry_ts = _parse_iso_utc(raw_ts) if isinstance(raw_ts, str) else None
                if entry_ts is None or entry_ts < cutoff:
                    continue
            entries.append(item)
    entries.reverse()
    return log_file, entries[:limit]


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_table(log_path: Path, entries: Sequence[dict[str, Any]]) -> str:
    """Format audit entries as a concise Markdown table."""
    if not entries:
        return f"no audit entries found ({log_path})"
    lines = [
        f"Audit log: `{log_path}` ({len(entries)} entry/entries, newest first)",
        "",
        "| Time (UTC) | Skill | Command | Dry run | Status | Exit | ms | Agent | Args |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in entries:
        argv = item.get("argv") or []
        args_text = " ".join(str(a) for a in argv)
        lines.append(
            f"| {_cell(item.get('ts', ''))} "
            f"| {_cell(item.get('skill', ''))} "
            f"| {_cell(item.get('command', ''))} "
            f"| {'yes' if item.get('dry_run') else 'no'} "
            f"| {_cell(item.get('status', ''))} "
            f"| {_cell(item.get('exit_code', ''))} "
            f"| {_cell(item.get('duration_ms', ''))} "
            f"| {_cell(item.get('agent', ''))} "
            f"| {_cell(args_text)} |"
        )
    return "\n".join(lines)
