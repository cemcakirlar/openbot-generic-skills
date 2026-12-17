"""Resolve the OpenBot shared config tree and per-skill folders.

``<Shared>/openbot-config`` holds ``skills/<slug>/`` for each skill and
``host/`` for host-wide files no skill owns. The root comes from an explicit
``shared_root`` (the Shared folder holding ``openbot-config``), then
``OPENBOT_SKILLS_HOME`` (which points directly at ``openbot-config``), then
discovery from the environment, the working directory and the user's home.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

CONFIG_HOME_NAME = "openbot-config"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class PathError(RuntimeError):
    """The shared config root is missing or ambiguous."""


def expand(value: str | os.PathLike[str]) -> Path:
    return Path(value).expanduser()


def is_valid_slug(slug: object) -> bool:
    return isinstance(slug, str) and bool(SLUG_RE.match(slug))


def require_slug(slug: object) -> str:
    if not is_valid_slug(slug):
        raise ValueError(f"not a valid skill slug: {slug!r}")
    assert isinstance(slug, str)
    return slug


def _openbot_root(start: Path) -> Path | None:
    try:
        current = start.expanduser().resolve()
    except OSError:
        return None
    for folder in (current, *current.parents):
        if (folder / "Agents").is_dir() and (folder / "Shared").is_dir():
            return folder
    return None


def _config_home_candidates() -> list[Path]:
    out: list[Path] = []
    shared = os.environ.get("OPENBOT_SHARED_DIR")
    if shared:
        out.append(expand(shared) / CONFIG_HOME_NAME)
    openbot_home = os.environ.get("OPENBOT_HOME")
    if openbot_home:
        out.append(expand(openbot_home) / "Shared" / CONFIG_HOME_NAME)

    root = _openbot_root(Path.cwd())
    if root:
        out.append(root / "Shared" / CONFIG_HOME_NAME)

    home = Path.home()
    fallback = home / "OpenBot" / "Shared" / CONFIG_HOME_NAME
    if fallback.exists() or (
        (home / "OpenBot" / "Agents").is_dir() and (home / "OpenBot" / "Shared").is_dir()
    ):
        out.append(fallback)

    unique: list[Path] = []
    seen: set[str] = set()
    for path in out:
        try:
            key = os.path.normcase(str(path.resolve()))
        except OSError:
            key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def config_home(shared_root: str | os.PathLike[str] | None = None) -> Path:
    """Return the ``openbot-config`` folder for this host."""
    if shared_root is not None:
        return expand(shared_root) / CONFIG_HOME_NAME
    override = os.environ.get("OPENBOT_SKILLS_HOME")
    if override:
        return expand(override)
    candidates = _config_home_candidates()
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise PathError(
            "no OpenBot root found with Agents and Shared folders; "
            "run setup with --shared-root <Shared path> or set OPENBOT_SKILLS_HOME"
        )
    listing = ", ".join(str(path) for path in candidates)
    raise PathError(
        f"more than one OpenBot Shared folder found ({listing}); "
        "run setup with --shared-root <Shared path> or set OPENBOT_SKILLS_HOME"
    )


def shared_root(shared_root_arg: str | os.PathLike[str] | None = None) -> Path:
    """Return the host's Shared folder, the parent of ``openbot-config``."""
    if shared_root_arg is not None:
        return expand(shared_root_arg)
    return config_home().parent


def skill_root(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    """The folder a skill owns under ``openbot-config/skills/<slug>``."""
    return config_home(shared_root) / "skills" / require_slug(slug)


def config_path(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "config.json"


def state_dir(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "state"


def temp_root(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "temp"


def manifest_path(slug: str, shared_root: str | os.PathLike[str] | None = None) -> Path:
    return skill_root(slug, shared_root) / "manifest.json"


def host_dir(shared_root: str | os.PathLike[str] | None = None) -> Path:
    """Host-wide data shared by every skill; never owned by one skill."""
    return config_home(shared_root) / "host"
