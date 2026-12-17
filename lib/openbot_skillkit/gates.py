"""Deterministic decision gates and their per-skill local state.

A gate wakes the agent only when the local fingerprint changed, a blocker is
present, no previous state exists, or ``force`` is set. ``read_only`` reports
the decision without touching state. Output is one JSON line with the
``{"wakeAgent": bool, "reason": str}`` contract.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, TextIO

from . import files, paths

GATE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _gate_path(skill: str, gate: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    if not isinstance(gate, str) or not GATE_RE.match(gate):
        raise ValueError(f"not a valid gate name: {gate!r}")
    return paths.state_dir(skill, shared_root) / f"{gate}.json"


def read_state(
    skill: str, gate: str, shared_root: str | os.PathLike[str] | None = None
) -> dict[str, Any] | None:
    path = _gate_path(skill, gate, shared_root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_state(
    skill: str, gate: str, state: dict[str, Any], shared_root: str | os.PathLike[str] | None = None
) -> Path:
    return files.atomic_write_json(_gate_path(skill, gate, shared_root), state, private=True)


def fingerprint(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def fingerprint_files(items: Iterable[str | os.PathLike[str]]) -> str:
    entries: list[dict[str, Any]] = []
    for item in items:
        path = Path(item)
        try:
            info = path.stat()
        except OSError:
            entries.append({"path": path.name, "exists": False})
            continue
        if path.is_file():
            entries.append(
                {
                    "path": path.name,
                    "exists": True,
                    "size": info.st_size,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
        else:
            entries.append({"path": path.name, "exists": True, "directory": True})
    return fingerprint(entries)


def run_gate(
    skill: str,
    gate: str,
    *,
    fingerprint_value: str,
    blockers: Iterable[str] = (),
    force: bool = False,
    read_only: bool = False,
    shared_root: str | os.PathLike[str] | None = None,
    detail: dict[str, Any] | None = None,
    stream: TextIO | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    blockers_list = [str(item) for item in blockers if item]
    previous = read_state(skill, gate, shared_root)
    if blockers_list:
        wake, reason = True, blockers_list[0]
    elif force:
        wake, reason = True, "forced"
    elif previous is None:
        wake, reason = True, "first_run"
    elif previous.get("fingerprint") != fingerprint_value:
        wake, reason = True, "changed"
    else:
        wake, reason = False, "unchanged"

    decision = {"wakeAgent": wake, "reason": reason}
    state: dict[str, Any] = {
        "schema_version": 1,
        "skill": skill,
        "gate": gate,
        "fingerprint": fingerprint_value,
        "blockers": blockers_list,
        "wakeAgent": wake,
        "reason": reason,
        "updated_at": _utc_now(),
    }
    if detail:
        state["detail"] = detail
    if not read_only:
        files.atomic_write_json(_gate_path(skill, gate, shared_root), state, private=True)
    print(json.dumps(decision, ensure_ascii=True), file=stream or sys.stdout)
    return decision, state
