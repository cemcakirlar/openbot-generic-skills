#!/usr/bin/env python3
"""Install or inspect the shared openbot_skillkit on this OpenBot host.

Run from a clone of openbot-generic-skills; no skill is needed:
    python3 bootstrap.py
    python3 bootstrap.py --shared-root PATH
    python3 bootstrap.py status [--shared-root PATH] [--json]
    python3 bootstrap.py install [--shared-root PATH] [--json]

With no command, ``bootstrap.py`` installs or updates the shared copy. The
target is ``<Shared>/openbot-skillkit/lib/openbot_skillkit`` with
``install.json`` beside ``lib/``.
"""

from __future__ import annotations

import pathlib
import sys
from typing import Any, Sequence

HERE = pathlib.Path(__file__).resolve()
REPO_ROOT = HERE.parent
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from openbot_skillkit import console, install as install_mod, paths  # noqa: E402


def _quote(value: str) -> str:
    return f'"{value}"' if any(ch.isspace() for ch in value) else value


def _error(args: Any, message: str) -> int:
    if args.json:
        console.print_json({"ok": False, "status": "error", "error": message})
    else:
        print(f"error: {message}", file=sys.stderr)
    return console.EXIT_ERROR


def _shared_root_ask(args: Any, action: str, exc: Exception) -> int:
    command = "python3 bootstrap.py status" if action == "status" else "python3 bootstrap.py"
    ask = (
        f"where is this host's Shared folder? ({exc}). "
        f"Run: {command} --shared-root <Shared path>"
    )
    payload = {"ok": False, "status": "shared_root_needed", "ask": ask, "error": str(exc)}
    console.emit(args.json, payload, f"ASK: {ask}")
    return console.EXIT_NEEDS_INPUT


def cmd_install(args: Any) -> int:
    try:
        result = install_mod.install(shared_root=args.shared_root)
    except paths.PathError as exc:
        return _shared_root_ask(args, "install", exc)
    except (install_mod.InstallError, OSError) as exc:
        return _error(args, str(exc))
    if result["status"] == "up_to_date":
        line = (
            f"up to date: openbot_skillkit {result['version']} at {result['path']} "
            f"({result['files']} files)"
        )
    else:
        line = (
            f"{result['status']}: openbot_skillkit {result['version']} at {result['path']} "
            f"({result['files']} files)"
        )
    console.emit(args.json, result, line)
    return console.EXIT_OK


def cmd_status(args: Any) -> int:
    try:
        result = install_mod.status(shared_root=args.shared_root)
    except paths.PathError as exc:
        return _shared_root_ask(args, "status", exc)
    except (install_mod.InstallError, OSError) as exc:
        return _error(args, str(exc))
    if result["status"] == "installed":
        state = "up to date" if result["up_to_date"] else "out of date; rerun bootstrap.py"
        line = (
            f"installed: openbot_skillkit {result['version']} at {result['path']} ({state})"
        )
        console.emit(args.json, result, line)
        return console.EXIT_OK
    if result["status"] == "not_installed":
        ask = (
            f"shared openbot_skillkit is not installed at {result['path']}; "
            "from the openbot-generic-skills repo run: "
            f"python3 bootstrap.py --shared-root {_quote(result['shared_root'])}"
        )
        console.emit(args.json, {**result, "ask": ask}, f"ASK: {ask}")
        return console.EXIT_NEEDS_INPUT
    problems = "; ".join(result.get("problems") or []) or str(result["status"])
    if args.json:
        console.print_json(result)
    else:
        print(f"error: {problems}", file=sys.stderr)
    return console.EXIT_ERROR


def build_parser() -> console.Parser:
    parser = console.Parser(
        prog="bootstrap.py",
        description="Install or inspect the shared openbot_skillkit (default command: install)",
        epilog=(
            "examples: python3 bootstrap.py | "
            "python3 bootstrap.py --shared-root /path/to/Shared | "
            "python3 bootstrap.py status"
        ),
    )
    parser.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    raw = list(sys.argv[1:] if argv is None else argv)
    command = "install"
    if raw and raw[0] in ("install", "status"):
        command = raw.pop(0)
    parser = build_parser()
    args = parser.parse_args(raw)
    args.command = command
    return int(cmd_install(args) if command == "install" else cmd_status(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
