"""Shared setup protocol: resolve root, ask for missing values, save, check.

A skill passes its config defaults, required keys, prompts and an optional
readiness callback. Exit codes: 0 configured and ready, 2 an answer or missing
key is needed, 1 invalid value or unusable config.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Iterable

from . import config, console, paths

Validator = Callable[[str, Any], str | None]
Readiness = Callable[[dict[str, Any]], dict[str, Any] | None]


def run_setup(
    skill: str,
    *,
    defaults: dict[str, Any] | None = None,
    provided: dict[str, Any] | None = None,
    required: Iterable[str] = (),
    prompts: dict[str, str] | None = None,
    shared_root: str | os.PathLike[str] | None = None,
    as_json: bool = False,
    validate: Validator | None = None,
    readiness: Readiness | None = None,
    owned: Iterable[str] = ("config.json", "state", "temp"),
    routine_patterns: Iterable[str] | None = None,
    dry_run: bool = False,
) -> int:
    defaults = dict(defaults or {})
    provided = {
        key: value for key, value in (provided or {}).items() if value is not None and value != ""
    }
    prompts = dict(prompts or {})
    validate = validate or (lambda _key, _value: None)

    for key, value in provided.items():
        try:
            error = validate(key, value)
        except ValueError as exc:
            error = str(exc)
        if error:
            payload = {"status": "invalid_value", "field": key, "error": error}
            console.emit(as_json, payload, f"invalid {key}: {error}")
            return console.EXIT_ERROR

    try:
        paths.config_home(shared_root)
    except paths.PathError as exc:
        ask = (
            f"where is this host's Shared folder? ({exc}). "
            "Run setup with --shared-root <Shared path>"
        )
        payload = {"status": "shared_root_needed", "ask": ask, "error": str(exc)}
        console.emit(as_json, payload, f"ASK: {ask}")
        return console.EXIT_NEEDS_INPUT

    path = paths.config_path(skill, shared_root)
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            existing = config.read_raw(skill, shared_root)
        except config.ConfigMissing as exc:
            payload = {"status": "config_unusable", "error": str(exc), "config": str(path)}
            console.emit(as_json, payload, f"config exists but is unusable: {exc}")
            return console.EXIT_ERROR

    merged = config.merge(defaults, existing)
    merged.update(provided)
    missing = [key for key in required if merged.get(key) in (None, "")]
    if missing:
        key = missing[0]
        ask = prompts.get(key, f"provide a value for {key} during setup")
        payload = {"status": "input_needed", "field": key, "missing": missing, "ask": ask}
        console.emit(as_json, payload, f"ASK: {ask}")
        return console.EXIT_NEEDS_INPUT

    for key, value in merged.items():
        if value in (None, "") or (key not in defaults and key not in provided):
            continue
        try:
            error = validate(key, value)
        except ValueError as exc:
            error = str(exc)
        if error:
            payload = {"status": "invalid_value", "field": key, "error": error}
            console.emit(as_json, payload, f"invalid {key}: {error}")
            return console.EXIT_ERROR

    would_write: list[str] = []
    if not path.is_file() or existing != merged:
        would_write.append(str(path))
        if not dry_run:
            config.save(skill, merged, shared_root)
    manifest_file = paths.manifest_path(skill, shared_root)
    if not manifest_file.is_file() or would_write:
        would_write.append(str(manifest_file))
    if not dry_run:
        config.write_manifest(
            skill,
            owned=owned,
            routine_patterns=routine_patterns,
            shared_root=shared_root,
        )

    result: dict[str, Any] = {"ready": True, "status": "configured", "details": {}, "line": None}
    if readiness is not None:
        result = readiness(dict(merged)) or result

    ready = bool(result.get("ready", True))
    status = result.get("status") or ("configured" if ready else "not_ready")
    payload: dict[str, Any] = {"status": status, "config": str(path)}
    details = result.get("details") or {}
    payload.update(details)
    if dry_run:
        payload["dry_run"] = True
        merged_would_write = list(payload.get("would_write") or [])
        for entry in would_write:
            if entry not in merged_would_write:
                merged_would_write.append(entry)
        payload["would_write"] = merged_would_write

    if ready:
        line = result.get("line") or f"configured: {path}"
        if dry_run and not line.startswith("dry-run"):
            line = f"dry-run: {line}"
        console.emit(as_json, payload, line)
        return console.EXIT_OK

    ask = result.get("ask") or "setup needs an answer"
    payload.setdefault("ask", ask)
    if result.get("next"):
        payload.setdefault("next", result["next"])
    if not as_json and result.get("line"):
        line_out = str(result["line"])
        if dry_run and not line_out.startswith("dry-run"):
            line_out = f"dry-run: {line_out}"
        print(line_out)
    console.emit(as_json, payload, f"ASK: {ask}")
    return console.EXIT_NEEDS_INPUT
