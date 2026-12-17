"""Install and inspect the shared openbot_skillkit on an OpenBot host.

The host-wide copy lives at ``<Shared>/openbot-skillkit/lib/openbot_skillkit``
with ``install.json`` beside ``lib/``. ``install`` copies the package from the
repository (or an explicit source package), swaps it in safely and records file
hashes; repeating it on an unchanged copy is a no-op. ``status`` verifies the
manifest and file hashes without writing anything.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import tempfile
from datetime import datetime, timezone
from typing import Any

from . import SKILLKIT_API, __version__, files, paths

ROOT_NAME = "openbot-skillkit"
LIB_NAME = "lib"
PACKAGE_NAME = "openbot_skillkit"
MANIFEST_NAME = "install.json"
SCHEMA_VERSION = 1
_IGNORED_NAMES = {".DS_Store", "Thumbs.db"}
_IGNORED_DIRS = {"__pycache__"}
_IGNORED_SUFFIXES = {".pyc", ".pyo"}


class InstallError(RuntimeError):
    """The shared copy cannot be installed or is unsafe to touch."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_source() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent


def skillkit_root(shared_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    return paths.shared_root(shared_root) / ROOT_NAME


def package_dir(shared_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    return skillkit_root(shared_root) / LIB_NAME / PACKAGE_NAME


def manifest_path(shared_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    return skillkit_root(shared_root) / MANIFEST_NAME


def _collect_files(source: pathlib.Path) -> dict[str, bytes]:
    if source.is_symlink() or not source.is_dir():
        raise InstallError(f"source package is missing or not a directory: {source}")
    collected: dict[str, bytes] = {}
    for current, dirnames, filenames in os.walk(source, followlinks=False):
        current_path = pathlib.Path(current)
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            path = current_path / dirname
            if dirname in _IGNORED_DIRS:
                continue
            if path.is_symlink():
                raise InstallError(f"source contains a symlink: {path}")
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            path = current_path / filename
            if path.is_symlink():
                raise InstallError(f"source contains a symlink: {path}")
            if filename in _IGNORED_NAMES or path.suffix in _IGNORED_SUFFIXES:
                continue
            if not path.is_file():
                continue
            rel = path.relative_to(source).as_posix()
            pure = pathlib.PurePosixPath(rel)
            if pure.is_absolute() or ".." in pure.parts or "\\" in rel:
                raise InstallError(f"unsafe source path: {rel}")
            collected[rel] = path.read_bytes()
    if "__init__.py" not in collected:
        raise InstallError(f"source package is missing __init__.py: {source}")
    return collected


def _hashes(file_map: dict[str, bytes]) -> dict[str, str]:
    return {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(file_map.items())}


def _read_manifest(path: pathlib.Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file() or path.is_symlink():
        return None, "install.json missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"install.json unreadable: {exc}"
    if not isinstance(data, dict):
        return None, "install.json must hold a JSON object"
    schema = data.get("schema_version")
    if schema != SCHEMA_VERSION or isinstance(schema, bool):
        return None, f"install.json schema_version must be {SCHEMA_VERSION}"
    if data.get("name") != ROOT_NAME:
        return None, "install.json name does not match openbot-skillkit"
    if not isinstance(data.get("version"), str) or not data["version"]:
        return None, "install.json version must be a non-empty string"
    api = data.get("skillkit_api")
    if not isinstance(api, int) or isinstance(api, bool):
        return None, "install.json skillkit_api must be an integer"
    entries = data.get("files")
    if not isinstance(entries, dict) or not entries:
        return None, "install.json files must be a non-empty object"
    for rel, digest in entries.items():
        if not isinstance(rel, str) or not rel:
            return None, "install.json file paths must be non-empty strings"
        pure = pathlib.PurePosixPath(rel)
        if pure.is_absolute() or ".." in pure.parts or "\\" in rel:
            return None, f"install.json path escapes the package: {rel}"
        if not isinstance(digest, str) or len(digest) != 64:
            return None, f"install.json has an invalid hash for {rel}"
        try:
            int(digest, 16)
        except ValueError:
            return None, f"install.json has an invalid hash for {rel}"
    return data, None


def _inspect_tree(package: pathlib.Path) -> tuple[dict[str, str], list[str]]:
    """Return hashes and unsafe entries for an installed package folder."""
    problems: list[str] = []
    hashes: dict[str, str] = {}
    if package.is_symlink():
        return {}, ["package path is a symlink"]
    if not package.is_dir():
        return {}, ["package folder missing"]

    def visit(folder: pathlib.Path, prefix: str) -> None:
        try:
            entries = sorted(os.scandir(folder), key=lambda entry: entry.name)
        except OSError as exc:
            problems.append(f"cannot read package folder: {exc}")
            return
        for entry in entries:
            path = pathlib.Path(entry.path)
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            is_junction = getattr(entry, "is_junction", None)
            if entry.is_symlink() or (callable(is_junction) and is_junction()):
                problems.append(f"package contains a link: {rel}")
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name in _IGNORED_DIRS:
                    continue
                visit(path, rel)
                continue
            if not entry.is_file(follow_symlinks=False):
                problems.append(f"package contains a special entry: {rel}")
                continue
            if entry.name in _IGNORED_NAMES or path.suffix in _IGNORED_SUFFIXES:
                continue
            try:
                data = path.read_bytes()
            except OSError as exc:
                problems.append(f"cannot read {rel}: {exc}")
                continue
            hashes[rel] = hashlib.sha256(data).hexdigest()

    visit(package, "")
    return hashes, problems


def _base_payload(shared_root: str | os.PathLike[str] | None) -> dict[str, Any]:
    shared = paths.shared_root(shared_root)
    root = shared / ROOT_NAME
    lib_dir = root / LIB_NAME
    package = lib_dir / PACKAGE_NAME
    manifest = root / MANIFEST_NAME
    return {
        "ok": False,
        "status": "not_installed",
        "shared_root": str(shared),
        "root": str(root),
        "lib_dir": str(lib_dir),
        "path": str(package),
        "manifest_path": str(manifest),
        "version": None,
        "skillkit_api": None,
        "files": 0,
        "up_to_date": False,
        "problems": [],
    }


def status(
    shared_root: str | os.PathLike[str] | None = None,
    *,
    source: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return install state, manifest integrity and source freshness."""
    src = pathlib.Path(source) if source is not None else default_source()
    source_hashes = _hashes(_collect_files(src))
    payload = _base_payload(shared_root)
    root = pathlib.Path(payload["root"])
    package = pathlib.Path(payload["path"])
    manifest_file = pathlib.Path(payload["manifest_path"])
    problems: list[str] = []

    if not package.exists() and not package.is_symlink():
        if manifest_file.exists():
            problems.append("package folder missing while install.json exists")
            payload["status"] = "invalid"
            payload["problems"] = problems
        return payload

    if root.is_symlink():
        problems.append("skillkit root is a symlink")
    hashes, tree_problems = _inspect_tree(package)
    problems.extend(tree_problems)
    manifest, error = _read_manifest(manifest_file)
    if error:
        problems.append(error)
    else:
        payload["version"] = manifest["version"]
        payload["skillkit_api"] = manifest["skillkit_api"]
        expected = manifest["files"]
        if not tree_problems and hashes != expected:
            changed = sorted(
                rel for rel in set(hashes) | set(expected) if hashes.get(rel) != expected.get(rel)
            )
            problems.append("installed files differ from install.json: " + ", ".join(changed))
        payload["up_to_date"] = (
            not problems
            and manifest["skillkit_api"] == SKILLKIT_API
            and manifest["version"] == __version__
            and hashes == source_hashes
        )
    payload["files"] = len(hashes)
    payload["problems"] = problems
    if problems:
        payload["status"] = "invalid"
        return payload
    payload["ok"] = True
    payload["status"] = "installed"
    return payload


def install(
    shared_root: str | os.PathLike[str] | None = None,
    *,
    source: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Install or update the shared package; an unchanged copy is left untouched."""
    src = pathlib.Path(source) if source is not None else default_source()
    source_files = _collect_files(src)
    desired = _hashes(source_files)
    current = status(shared_root, source=src)
    if current["ok"] and current["up_to_date"]:
        current["status"] = "up_to_date"
        return current

    root = pathlib.Path(current["root"])
    lib_dir = pathlib.Path(current["lib_dir"])
    package = pathlib.Path(current["path"])
    manifest_file = pathlib.Path(current["manifest_path"])
    if root.is_symlink():
        raise InstallError(f"refusing to install through a symlinked folder: {root}")
    if root.exists() and not root.is_dir():
        raise InstallError(f"skillkit root is not a directory: {root}")
    if lib_dir.is_symlink() or (lib_dir.exists() and not lib_dir.is_dir()):
        raise InstallError(f"lib path is a symlink or not a directory: {lib_dir}")
    if package.is_symlink() or (package.exists() and not package.is_dir()):
        raise InstallError(f"package path is a symlink or not a directory: {package}")
    if manifest_file.is_symlink() or (manifest_file.exists() and not manifest_file.is_file()):
        raise InstallError(f"manifest path is a symlink or not a file: {manifest_file}")

    existed = package.exists()
    root.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = pathlib.Path(tempfile.mkdtemp(prefix=".stage-", dir=str(lib_dir)))
    try:
        stage_package = stage_dir / PACKAGE_NAME
        stage_package.mkdir()
        for rel, data in sorted(source_files.items()):
            dest = stage_package.joinpath(*rel.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        backup = stage_dir / "previous"
        if package.exists():
            os.replace(package, backup)
        try:
            os.replace(stage_package, package)
        except BaseException:
            if backup.exists() and not package.exists():
                os.replace(backup, package)
            raise
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "name": ROOT_NAME,
            "version": __version__,
            "skillkit_api": SKILLKIT_API,
            "installed_at": _utc_now(),
            "files": desired,
        }
        try:
            files.atomic_write_json(manifest_file, manifest)
        except BaseException:
            if package.exists():
                files.remove_tree(package)
            if backup.exists():
                os.replace(backup, package)
            raise
    finally:
        if stage_dir.exists():
            files.remove_tree(stage_dir)

    result = status(shared_root, source=src)
    if not result["ok"]:
        raise InstallError(
            "install finished but verification failed: " + "; ".join(result["problems"])
        )
    result["status"] = "updated" if existed else "installed"
    return result
