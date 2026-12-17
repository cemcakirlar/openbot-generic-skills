"""Per-skill scratch folders under ``<skill_root>/temp`` with a small CLI.

Module CLI:
    python -m openbot_skillkit.scratch new <skill> [--name run] [--shared-root PATH] [--json]
    python -m openbot_skillkit.scratch list <skill> [--shared-root PATH] [--json]
    python -m openbot_skillkit.scratch clean <skill> <run-path> [--shared-root PATH] [--json]
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Sequence

from . import console, files, paths

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_RUN_MARKER = ".openbot-scratch.json"


def _safe_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValueError(f"not a valid scratch name: {name!r}")
    return name


def new_run(
    skill: str, name: str = "run", shared_root: str | os.PathLike[str] | None = None
) -> Path:
    root = paths.temp_root(skill, shared_root)
    root.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix=f"{_safe_name(name)}-", dir=str(root)))
    files.atomic_write_json(run / _RUN_MARKER, {"skill": skill, "name": name}, private=True)
    return run


def list_runs(skill: str, shared_root: str | os.PathLike[str] | None = None) -> list[Path]:
    root = paths.temp_root(skill, shared_root)
    if not root.is_dir():
        return []
    return sorted(
        (item for item in root.iterdir() if item.is_dir() and not item.is_symlink()),
        key=lambda item: item.name,
    )


def clean_run(
    run_path: str | os.PathLike[str],
    skill: str,
    shared_root: str | os.PathLike[str] | None = None,
) -> bool:
    root = paths.temp_root(skill, shared_root).resolve()
    target = Path(run_path).expanduser()
    if target.is_symlink():
        raise ValueError(f"refusing to remove a symlink: {target}")
    resolved = target.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError(f"path is outside the skill temp folder: {target}") from None
    if resolved == root:
        raise ValueError("refusing to remove the skill temp folder itself")
    if not resolved.is_dir():
        raise FileNotFoundError(str(target))
    files.remove_tree(resolved)
    return True


def _emit(as_json: bool, payload: dict, line: str) -> None:
    console.emit(as_json, payload, line)


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    parser = console.Parser(prog="scratch.py")
    sub = parser.add_subparsers(dest="command", required=True)

    for command in ("new", "list", "clean"):
        child = sub.add_parser(command)
        child.add_argument("skill")
        if command == "new":
            child.add_argument("--name", default="run")
        if command == "clean":
            child.add_argument("run_path")
        child.add_argument("--shared-root")
        child.add_argument("--json", action="store_true")

    args = parser.parse_args(None if argv is None else list(argv))
    try:
        if args.command == "new":
            run = new_run(args.skill, args.name, shared_root=args.shared_root)
            _emit(args.json, {"path": str(run)}, str(run))
            return console.EXIT_OK
        if args.command == "list":
            runs = list_runs(args.skill, shared_root=args.shared_root)
            payload = {"skill": args.skill, "runs": [str(item) for item in runs]}
            line = "\n".join(str(item) for item in runs) if runs else "no scratch runs"
            _emit(args.json, payload, line)
            return console.EXIT_OK
        clean_run(args.run_path, args.skill, shared_root=args.shared_root)
        _emit(args.json, {"removed": str(Path(args.run_path).resolve())}, f"removed: {args.run_path}")
        return console.EXIT_OK
    except paths.PathError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_NEEDS_INPUT
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
