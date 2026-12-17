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
