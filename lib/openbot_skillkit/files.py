"""Cross-platform filesystem primitives used by the shared skill kit.

Writes are atomic (same-directory temporary file followed by ``os.replace``),
text is always UTF-8 with LF newlines, permission changes are best-effort on
POSIX only, and directory removal clears read-only bits that Windows keeps.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path


def guarded_chmod(path: Path, mode: int) -> None:
    """Apply a POSIX mode when possible; do nothing on Windows or on refusal."""
    if os.name != "posix":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def atomic_write_text(path: str | os.PathLike[str], text: str, *, private: bool = False) -> Path:
    """Write UTF-8 text through a temporary file and replace the target atomically."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if private:
            guarded_chmod(tmp, 0o600)
        os.replace(tmp, target)
        if private:
            guarded_chmod(target, 0o600)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return target


def atomic_write_json(path: str | os.PathLike[str], value: object, *, private: bool = False) -> Path:
    """Write a JSON value atomically as UTF-8 text with a trailing newline."""
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    return atomic_write_text(path, text, private=private)


def is_within(child: str | os.PathLike[str], parent: str | os.PathLike[str]) -> bool:
    """Return True when ``child`` resolves inside (or equal to) ``parent``."""
    child_path = Path(child).resolve()
    parent_path = Path(parent).resolve()
    try:
        child_path.relative_to(parent_path)
    except ValueError:
        return False
    return True


def _on_rm_error(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        raise


def remove_tree(folder: str | os.PathLike[str]) -> None:
    """Remove a directory tree, including read-only entries on Windows."""
    target = Path(folder)
    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=_on_rm_error)
    else:
        shutil.rmtree(target, onerror=_on_rm_error)
