"""Resolve and load the shared ``openbot_skillkit`` package at runtime.

OpenBot installs only the skill folder, not the repository ``lib/`` directory.
A skill therefore resolves the shared package in this order:

1. ``OPENBOT_SKILLKIT_PATH``: directory containing ``openbot_skillkit/``.
2. A repository checkout: an ancestor of the skill script with
   ``lib/openbot_skillkit/__init__.py``.
3. The host shared install: ``<Shared>/openbot-skillkit/lib``.

If the package is missing, cannot be imported, or exposes an incompatible
``SKILLKIT_API``, ``load_skillkit`` raises ``SkillkitUnavailable`` carrying a
machine-readable payload and an ``ASK:`` hint with the install command.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

PACKAGE = "openbot_skillkit"
INSTALL_DIR_NAME = "openbot-skillkit"


class SkillkitUnavailable(RuntimeError):
    """The shared library is missing, unusable or incompatible."""

    def __init__(self, payload: dict[str, Any]):
        super().__init__(str(payload.get("ask") or payload.get("status") or "openbot_skillkit unavailable"))
        self.payload = payload


def _prescan_shared_root(argv: Sequence[str]) -> Path | None:
    for index, token in enumerate(argv):
        if token == "--shared-root":
            if index + 1 < len(argv):
                return Path(argv[index + 1]).expanduser()
            return None
        if token.startswith("--shared-root="):
            value = token.split("=", 1)[1]
            if value:
                return Path(value).expanduser()
    return None


def _openbot_root(start: Path) -> Path | None:
    try:
        current = start.expanduser().resolve()
    except OSError:
        return None
    if current.is_file():
        current = current.parent
    for folder in (current, *current.parents):
        if (folder / "Agents").is_dir() and (folder / "Shared").is_dir():
            return folder
    return None


def _unique_paths(candidates: Sequence[Path]) -> list[Path]:
    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _shared_candidates(
    script_path: Path,
    argv: Sequence[str],
    environ: Mapping[str, str],
    home: Path,
) -> list[Path]:
    candidates: list[Path] = []
    cli = _prescan_shared_root(argv)
    if cli is not None:
        candidates.append(cli)
    skills_home = environ.get("OPENBOT_SKILLS_HOME")
    if skills_home:
        candidates.append(Path(skills_home).expanduser().parent)
    shared_dir = environ.get("OPENBOT_SHARED_DIR")
    if shared_dir:
        candidates.append(Path(shared_dir).expanduser())
    openbot_home = environ.get("OPENBOT_HOME")
    if openbot_home:
        candidates.append(Path(openbot_home).expanduser() / "Shared")
    root = _openbot_root(script_path)
    if root is not None:
        candidates.append(root / "Shared")
    root = _openbot_root(Path.cwd())
    if root is not None:
        candidates.append(root / "Shared")
    fallback = home.expanduser() / "OpenBot" / "Shared"
    fallback_root = fallback.parent
    if fallback.exists() or ((fallback_root / "Agents").is_dir() and fallback.is_dir()):
        candidates.append(fallback)
    return _unique_paths(candidates)


def _repo_lib(script_path: Path) -> Path | None:
    try:
        resolved = script_path.resolve()
    except OSError:
        resolved = script_path
    for folder in resolved.parents:
        candidate = folder / "lib"
        if (candidate / PACKAGE / "__init__.py").is_file():
            return candidate
    return None


def _quote(value: str) -> str:
    return f'"{value}"' if any(ch.isspace() for ch in value) else value


GENERIC_SKILLS_SLUG = "openbot-generic-skills"
GENERIC_REPO_PATH = "developer/openbot-generic-skills"


def _host_repo_config(shared_candidates: Sequence[Path]) -> tuple[str | None, str | None]:
    """Read repo_url and repo_path from the host config without importing the package."""
    for shared in shared_candidates:
        config_path = shared / "openbot-config" / "skills" / GENERIC_SKILLS_SLUG / "config.json"
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        raw_url = data.get("repo_url")
        raw_path = data.get("repo_path")
        repo_url = raw_url.strip() if isinstance(raw_url, str) and raw_url.strip() else None
        repo_path = raw_path.strip() if isinstance(raw_path, str) and raw_path.strip() else None
        if repo_url or repo_path:
            return repo_url, repo_path
    return None, None


def _install_command(shared_hint: str | None) -> str:
    target = _quote(shared_hint) if shared_hint else "<Shared path>"
    return f"python3 bootstrap.py --shared-root {target}"


def _missing_clone_option(
    install_cmd: str, repo_url: str | None, repo_path: str | None
) -> str:
    path = repo_path or GENERIC_REPO_PATH
    if repo_url:
        return (
            f"if the repository folder is missing, run: git clone -- {_quote(repo_url)} {_quote(path)}; "
            f"then inside it run: {install_cmd}"
        )
    return (
        "if the repository folder is missing, clone the openbot-generic-skills "
        f"repository into {path} from its remote URL (set repo_url in the host "
        "config with: python3 bootstrap.py setup --repo-url <url>); then inside it run: "
        + install_cmd
    )


def _recovery_options(
    kind: str,
    shared_hint: str | None,
    *,
    required_api: int = 1,
    override_path: str | None = None,
    repo_config: tuple[str | None, str | None] = (None, None),
) -> list[str]:
    install_cmd = _install_command(shared_hint)
    missing_clone = _missing_clone_option(install_cmd, repo_config[0], repo_config[1])
    options: list[str] = []
    if kind == "override":
        options.append(
            f"fix or unset OPENBOT_SKILLKIT_PATH so it points to a directory containing {PACKAGE}/"
            + (f" (current: {override_path})" if override_path else "")
        )
        options.append(
            "after fixing the override, reinstall the host library from a clone of the repo: "
            + install_cmd
        )
        options.append(missing_clone)
    elif kind == "missing":
        options.append(f"from an existing clone of openbot-generic-skills run: {install_cmd}")
        options.append(missing_clone)
        options.append(f"or set OPENBOT_SKILLKIT_PATH to a directory containing {PACKAGE}/")
    elif kind == "unusable":
        options.append(
            f"repair the shared library from an existing clone of openbot-generic-skills: {install_cmd}"
        )
        options.append(missing_clone)
        options.append(f"or set OPENBOT_SKILLKIT_PATH to a working copy of {PACKAGE}/")
    elif kind == "incompatible":
        options.append(
            f"update the shared library to API {required_api} from an existing clone of openbot-generic-skills: "
            + install_cmd
        )
        options.append(missing_clone)
        options.append(
            f"or set OPENBOT_SKILLKIT_PATH to a copy of {PACKAGE}/ with SKILLKIT_API {required_api}"
        )
    return options


def _recovery(kind: str, options: Sequence[str]) -> dict[str, Any]:
    return {"automatic": False, "kind": kind, "options": list(options)}


def _ask(prefix: str, options: Sequence[str]) -> str:
    joined = "; ".join(f"[{index}] {option}" for index, option in enumerate(options, 1))
    return (
        f"{prefix}; ask the owner to choose one recovery option "
        f"(no automatic repair was attempted): {joined}"
    )


def load_skillkit(
    script_path: str | os.PathLike[str],
    argv: Sequence[str] | None = None,
    *,
    required_api: int = 1,
    required_modules: Sequence[str] = (),
    environ: Mapping[str, str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Find the shared package, add it to ``sys.path`` and verify its API."""
    script = Path(script_path)
    args = list(argv or [])
    env = os.environ if environ is None else environ
    home_path = Path(home) if home is not None else Path.home()
    shared_candidates = _shared_candidates(script, args, env, home_path)
    shared_hint = str(shared_candidates[0]) if shared_candidates else None
    repo_config = _host_repo_config(shared_candidates)

    checked: list[str] = []
    override = env.get("OPENBOT_SKILLKIT_PATH")
    selected: tuple[Path, str] | None = None
    if override:
        override_path = Path(override).expanduser()
        checked.append(str(override_path))
        if (override_path / PACKAGE / "__init__.py").is_file():
            selected = (override_path, "override")
        else:
            options = _recovery_options(
                "override",
                shared_hint,
                override_path=str(override_path),
                repo_config=repo_config,
            )
            ask = _ask(
                f"OPENBOT_SKILLKIT_PATH does not contain {PACKAGE}: {override_path}",
                options,
            )
            raise SkillkitUnavailable(
                {
                    "status": "skillkit_missing",
                    "reason": "override_missing",
                    "ask": ask,
                    "recovery": _recovery("override", options),
                    "override": str(override_path),
                    "required_api": required_api,
                    "shared_hint": shared_hint,
                    "searched": checked,
                }
            )
    else:
        repo_lib = _repo_lib(script)
        if repo_lib is not None:
            checked.append(str(repo_lib))
            selected = (repo_lib, "repo")
        else:
            for shared in shared_candidates:
                lib_dir = shared / INSTALL_DIR_NAME / "lib"
                checked.append(str(lib_dir))
                if (lib_dir / PACKAGE / "__init__.py").is_file():
                    selected = (lib_dir, "host")
                    break

    if selected is None:
        options = _recovery_options("missing", shared_hint, repo_config=repo_config)
        ask = _ask(f"shared {PACKAGE} is not installed", options)
        raise SkillkitUnavailable(
            {
                "status": "skillkit_missing",
                "reason": "not_installed",
                "ask": ask,
                "recovery": _recovery("missing", options),
                "required_api": required_api,
                "shared_hint": shared_hint,
                "searched": checked,
            }
        )

    lib_dir, source = selected
    lib_text = str(lib_dir)
    if lib_text in sys.path:
        sys.path.remove(lib_text)
    sys.path.insert(0, lib_text)
    try:
        package = importlib.import_module(PACKAGE)
    except Exception as exc:  # broken or half-copied package
        options = _recovery_options("unusable", shared_hint, repo_config=repo_config)
        ask = _ask(
            f"{PACKAGE} at {lib_text} could not be imported ({exc})",
            options,
        )
        raise SkillkitUnavailable(
            {
                "status": "skillkit_unusable",
                "reason": "import_failed",
                "ask": ask,
                "recovery": _recovery("unusable", options),
                "path": lib_text,
                "source": source,
                "required_api": required_api,
                "error": str(exc),
                "shared_hint": shared_hint,
                "searched": checked,
            }
        ) from None

    found_api = getattr(package, "SKILLKIT_API", None)
    if isinstance(found_api, bool) or found_api != required_api:
        options = _recovery_options(
            "incompatible",
            shared_hint,
            required_api=required_api,
            repo_config=repo_config,
        )
        ask = _ask(
            f"{PACKAGE} API {found_api!r} at {lib_text} does not match required API {required_api}",
            options,
        )
        raise SkillkitUnavailable(
            {
                "status": "skillkit_incompatible",
                "reason": "api_mismatch",
                "ask": ask,
                "recovery": _recovery("incompatible", options),
                "path": lib_text,
                "source": source,
                "required_api": required_api,
                "found_api": found_api,
                "shared_hint": shared_hint,
                "searched": checked,
            }
        )

    missing_modules: list[str] = []
    for mod_name in required_modules:
        try:
            importlib.import_module(f"{PACKAGE}.{mod_name}")
        except Exception:
            missing_modules.append(mod_name)
    if missing_modules:
        options = _recovery_options(
            "incompatible",
            shared_hint,
            required_api=required_api,
            repo_config=repo_config,
        )
        missing_text = ", ".join(missing_modules)
        ask = _ask(
            f"{PACKAGE} at {lib_text} is missing required module(s): {missing_text}",
            options,
        )
        raise SkillkitUnavailable(
            {
                "status": "skillkit_incompatible",
                "reason": "missing_module",
                "missing_modules": missing_modules,
                "ask": ask,
                "recovery": _recovery("incompatible", options),
                "path": lib_text,
                "source": source,
                "required_api": required_api,
                "found_api": found_api,
                "shared_hint": shared_hint,
                "searched": checked,
            }
        )

    return {
        "lib_dir": lib_text,
        "source": source,
        "api": found_api,
        "version": getattr(package, "__version__", None),
        "shared_hint": shared_hint,
        "searched": checked,
    }
