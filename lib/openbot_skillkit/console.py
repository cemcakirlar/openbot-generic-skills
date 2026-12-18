"""CLI console helpers with stable output encoding and exit codes."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, TextIO

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NEEDS_INPUT = 2
EXIT_DIFF = 3


def configure_stdio() -> None:
    """Prefer UTF-8 on stdout and stderr; never fail if the stream cannot change."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


class Parser(argparse.ArgumentParser):
    """Bad usage is an error (exit 1); exit 2 means an answer is needed."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def print_json(data: Any, *, stream: TextIO | None = None) -> None:
    """Print ASCII-safe JSON so console code pages cannot corrupt the output."""
    print(json.dumps(data, ensure_ascii=True, indent=2), file=stream or sys.stdout)


def emit(as_json: bool, payload: dict[str, Any], line: str, *, stream: TextIO | None = None) -> None:
    if as_json:
        print_json(payload, stream=stream)
    else:
        print(line, file=stream or sys.stdout)


def emit_payload(as_json: bool, payload: dict[str, Any], code: int, line: str) -> int:
    """Emit ``payload`` or ``line`` and return ``code``."""
    emit(as_json, payload, line)
    return code


def emit_invalid(as_json: bool, field: str, error: str) -> int:
    """Emit standard invalid-value error response and return ``EXIT_ERROR``."""
    payload = {"ok": False, "status": "invalid_value", "field": field, "error": error}
    return emit_payload(as_json, payload, EXIT_ERROR, f"invalid {field}: {error}")


def add_shared_args(parser: argparse.ArgumentParser, *, json_flag: bool = True) -> None:
    """Register standard ``--shared-root`` and optional ``--json`` CLI arguments."""
    parser.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    if json_flag:
        parser.add_argument("--json", action="store_true")


def emit_shared_root_ask(as_json: bool, action: str, exc: Exception) -> int:
    """Emit standard exit-2 ``shared_root_needed`` response and return ``EXIT_NEEDS_INPUT``."""
    ask = (
        f"where is this host's Shared folder? ({exc}). "
        f"Run: python3 scripts/skill.py {action} --shared-root <Shared path>"
    )
    payload = {"ok": False, "status": "shared_root_needed", "ask": ask, "error": str(exc)}
    emit(as_json, payload, f"ASK: {ask}")
    return EXIT_NEEDS_INPUT
