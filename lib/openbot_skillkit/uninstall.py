"""Uninstall one skill's managed data folder safely.

Only ``<Shared>/openbot-config/skills/<slug>/`` is deleted. Host-wide data,
other skill folders, installed skill copies and OpenBot routines are never
touched. Dry run is the default; ``yes=True`` removes the folder after
checking that it is not a symlink and contains no links or special entries.
"""

from __future__ import annotations

import os
import pathlib
import sys
from typing import Any

from . import config, console, files, paths


def _walk_tree(folder: pathlib.Path) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    file_entries: list[dict[str, Any]] = []
    directories: list[str] = []
    links: list[str] = []

    def visit(current: pathlib.Path) -> None:
        entries = sorted(os.scandir(current), key=lambda entry: entry.name)
        for entry in entries:
            path = pathlib.Path(entry.path)
            rel = path.relative_to(folder).as_posix()
            is_junction = getattr(entry, "is_junction", None)
            if entry.is_symlink() or (callable(is_junction) and is_junction()):
                links.append(rel)
            elif entry.is_dir(follow_symlinks=False):
                directories.append(rel)
                visit(path)
            elif entry.is_file(follow_symlinks=False):
                info = entry.stat(follow_symlinks=False)
                file_entries.append({"path": rel, "bytes": info.st_size})
            else:
                links.append(rel)

    visit(folder)
    return file_entries, directories, links


def inspect(
    skill: str, shared_root: str | os.PathLike[str] | None = None
) -> dict[str, Any]:
    """Describe what would be removed without changing anything."""
    skill = paths.require_slug(skill)
    root = paths.config_home(shared_root)
    folder = root / "skills" / skill
    entry: dict[str, Any] = {
        "slug": skill,
        "path": str(folder),
        "exists": False,
        "status": "absent",
        "files": [],
        "directories": [],
        "symlinks": [],
        "file_count": 0,
        "total_bytes": 0,
        "manifest": None,
        "manifest_error": None,
        "problems": [],
    }
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        entry["exists"] = True
        entry["status"] = "unsafe"
        entry["problems"].append("skill folder is a symlink or not a directory")
        return entry
    if not folder.is_dir():
        return entry
    if not files.is_within(folder, root / "skills"):
        entry["exists"] = True
        entry["status"] = "unsafe"
        entry["problems"].append("skill folder resolves outside the managed skills tree")
        return entry

    entry["exists"] = True
    manifest, error = config.read_manifest(skill, shared_root)
    entry["manifest"] = manifest
    entry["manifest_error"] = error
    file_entries, directories, links = _walk_tree(folder)
    entry["files"] = file_entries
    entry["directories"] = directories
    entry["symlinks"] = links
    entry["file_count"] = len(file_entries)
    entry["total_bytes"] = sum(item["bytes"] for item in file_entries)

    if error and error != "manifest.json missing":
        entry["status"] = "invalid-manifest"
        entry["problems"].append(error)
    if links:
        entry["problems"].append("folder contains symlinks or special entries: " + ", ".join(links))
        if entry["status"] not in ("invalid-manifest",):
            entry["status"] = "unsafe"
    if not entry["problems"]:
        entry["status"] = "managed" if manifest is not None else "unregistered"
    return entry


def _human_listing(entry: dict[str, Any]) -> str:
    lines = [
        f"dry run: would remove {entry['path']} "
        f"({entry['file_count']} files, {entry['total_bytes']} bytes)"
    ]
    for item in entry["files"]:
        lines.append(f"  {item['path']}")
    lines.append("run again with --yes to delete")
    return "\n".join(lines)


def uninstall(
    skill: str,
    *,
    shared_root: str | os.PathLike[str] | None = None,
    yes: bool = False,
    as_json: bool = False,
) -> int:
    try:
        skill = paths.require_slug(skill)
        root = paths.config_home(shared_root)
    except ValueError as exc:
        console.emit(as_json, {"status": "error", "error": str(exc)}, f"error: {exc}")
        return console.EXIT_ERROR
    except paths.PathError as exc:
        ask = (
            f"where is this host's Shared folder? ({exc}). "
            "Run uninstall with --shared-root <Shared path>"
        )
        console.emit(
            as_json,
            {"status": "shared_root_needed", "ask": ask, "error": str(exc)},
            f"ASK: {ask}",
        )
        return console.EXIT_NEEDS_INPUT

    entry = inspect(skill, shared_root)
    payload: dict[str, Any] = {
        "slug": skill,
        "path": entry["path"],
        "status": entry["status"],
        "dry_run": not yes,
        "file_count": entry["file_count"],
        "total_bytes": entry["total_bytes"],
        "files": [item["path"] for item in entry["files"]],
        "removed": False,
    }

    if entry["status"] == "absent":
        console.emit(
            as_json,
            payload,
            f"nothing to remove for {skill} at {entry['path']}",
        )
        return console.EXIT_OK

    if entry["problems"]:
        message = "; ".join(entry["problems"])
        if as_json:
            console.print_json({**payload, "error": message})
        else:
            print(f"error: {message}; refusing to remove {entry['path']}", file=sys.stderr)
        return console.EXIT_ERROR

    if not yes:
        console.emit(as_json, payload, _human_listing(entry))
        return console.EXIT_OK

    folder = pathlib.Path(entry["path"])
    if folder.is_symlink() or not folder.is_dir() or not files.is_within(folder, root / "skills"):
        message = "skill folder changed before removal; refusing to delete"
        if as_json:
            console.print_json({**payload, "error": message})
        else:
            print(f"error: {message}", file=sys.stderr)
        return console.EXIT_ERROR
    files.remove_tree(folder)
    payload["removed"] = True
    payload["status"] = "removed"
    console.emit(
        as_json,
        payload,
        f"removed {entry['path']} ({entry['file_count']} files, {entry['total_bytes']} bytes)",
    )
    return console.EXIT_OK
