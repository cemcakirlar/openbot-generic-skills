#!/usr/bin/env python3
"""Repository entry point for openbot-generic-skills, with the skill contract.

The repository behaves like a skill collection built on ``openbot_skillkit``.
It exposes the common commands (describe, setup, status, gate, catalog,
verify, uninstall, selftest) and never installs any skill automatically.

Run from a clone of openbot-generic-skills:
    python3 bootstrap.py                    # default: setup, install/update the shared library and report status
    python3 bootstrap.py --shared-root PATH
    python3 bootstrap.py status --json
    python3 bootstrap.py catalog --json
    python3 bootstrap.py availability [--workspace PATH] [--json]
    python3 bootstrap.py install-guide <slug> --json
    python3 bootstrap.py refresh-guide <slug> --json
    python3 bootstrap.py verify
    python3 bootstrap.py doctor
    python3 bootstrap.py gate [--dry-run] [--force]
    python3 bootstrap.py uninstall [--dry-run | --yes]
    python3 bootstrap.py selftest
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shlex
import subprocess
import sys
import urllib.parse
from typing import Any, Sequence

HERE = pathlib.Path(__file__).resolve()
REPO_ROOT = HERE.parent
LIB_DIR = REPO_ROOT / "lib"
SKILLS_DIR = REPO_ROOT / "skills"
REPO_WORKSPACE_PATH = "developer/openbot-generic-skills"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))


def _repo_lib_fail(status: str, problem: str) -> None:
    options = [
        "restore this checkout with: git checkout -- lib (or git pull)",
        "or clone the repository again from its remote URL into "
        f"{REPO_WORKSPACE_PATH}",
        "then from the repository root run: python3 bootstrap.py --shared-root <Shared path>",
    ]
    ask = (
        f"{problem}; ask the owner to choose one recovery option "
        "(no automatic repair was attempted): "
        + "; ".join(f"[{index}] {option}" for index, option in enumerate(options, 1))
    )
    if "--json" in sys.argv[1:]:
        console_payload = {
            "ok": False,
            "status": status,
            "ask": ask,
            "recovery": {"automatic": False, "options": options},
        }
        print(json.dumps(console_payload, ensure_ascii=True, indent=2))
    else:
        print(f"ASK: {ask}")
    raise SystemExit(2)


if not (LIB_DIR / "openbot_skillkit" / "__init__.py").is_file():
    _repo_lib_fail(
        "repo_lib_missing",
        f"shared library source is missing from this checkout at {LIB_DIR / 'openbot_skillkit'}",
    )
try:
    from openbot_skillkit import (  # noqa: E402
        SKILLKIT_API,
        __version__ as SKILLKIT_VERSION,
        audit as audit_mod,
        config as skill_config,
        console,
        gates,
        install as install_mod,
        paths,
        setup as setup_mod,
        uninstall as uninstall_mod,
    )
except Exception as exc:  # broken or incomplete checkout lib/
    _repo_lib_fail(
        "repo_lib_unusable",
        f"shared library source in this checkout could not be imported ({exc})",
    )

import doctor as doctor_mod  # noqa: E402


SLUG = "openbot-generic-skills"
VERSION = "1.2.1"
SUMMARY = (
    "Set up the shared openbot_skillkit on this host, report repository readiness "
    "with the skill catalog and recommended install order, and wait for the owner "
    "before installing any skill."
)
COMMANDS = {
    "describe": "print the repository skill signature and catalog as JSON",
    "setup": "install or update only the shared library, record repo state and report readiness",
    "status": "read-only readiness check with library, setup state and skill catalog",
    "gate": "deterministic wake decision: missing or stale setup or changed repo state",
    "doctor": "genericness and portability gate for repository files and host config leakage",
    "audit": "query the secret-redacted skill and bootstrap command audit log",
    "catalog": "list skills in this repo in recommended install order as a described table",
    "availability": "show repo skills as a described table with what is installed, missing or different in this workspace",
    "install-guide": "print the OpenBot local skill tool steps for a repo skill without copying files",
    "refresh-guide": "print the pull, bootstrap and OpenBot local skill tool steps to refresh an installed repo skill",
    "verify": "re-read the shared install and repo setup to confirm they are ready",
    "uninstall": "list then remove only this repo skill's managed data folder",
    "selftest": "run the offline test suites without touching the real host config",
}
EXIT_CODES = {
    "0": "ok or ready",
    "1": "error or failed check",
    "2": "setup or answer needed",
    "3": "verification mismatch",
}
KNOWN_COMMANDS = (
    "describe",
    "setup",
    "status",
    "gate",
    "doctor",
    "audit",
    "catalog",
    "availability",
    "install-guide",
    "refresh-guide",
    "verify",
    "uninstall",
    "selftest",
)
NEXT_REPORT = (
    "report this status to the owner and stop; relay the skill catalog as the Markdown "
    "table with columns #, Skill, Version and Description, never as a comma-separated "
    "list of names, and keep the recommended install order; install a skill only when "
    "the owner asks, then use OpenBot local skill tools (create_skill/revise_skill); "
    "never copy files into .agents/skills or .claude/skills"
)
SKILL_INSTALL_METHOD = "openbot-local-skill-tools"
SKILL_INSTALL_TOOLS = [
    "openbot.list_local_skills",
    "openbot.read_local_skill",
    "openbot.create_skill",
    "openbot.revise_skill",
    "openbot.install_local_skill",
    "openbot.uninstall_skill",
]
SKILL_INSTALL_NEVER = [
    "copy, rsync, or write a skill folder directly into .agents/skills or .claude/skills",
    "create .openbot-managed.json or edit installed copies by hand",
    "delete a skill folder under .agents/skills or .claude/skills by hand",
]


def _quote(value: str) -> str:
    return f'"{value}"' if any(ch.isspace() for ch in value) else value


def _error(args: Any, message: str) -> int:
    if getattr(args, "json", False):
        console.print_json({"ok": False, "status": "error", "error": message})
    else:
        print(f"error: {message}", file=sys.stderr)
    return console.EXIT_ERROR


def _shared_root_ask(args: Any, action: str, exc: Exception) -> int:
    command = "python3 bootstrap.py" if action == "setup" else f"python3 bootstrap.py {action}"
    ask = (
        f"where is this host's Shared folder? ({exc}). "
        f"Run: {command} --shared-root <Shared path>"
    )
    payload = {"ok": False, "status": "shared_root_needed", "ask": ask, "error": str(exc)}
    console.emit(getattr(args, "json", False), payload, f"ASK: {ask}")
    return console.EXIT_NEEDS_INPUT


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    result: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        key = key.strip()
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in result:
            result[key] = value
    return result


def _first_sentence(text: str) -> str:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return ""
    best = len(cleaned)
    for marker in (". ", "? ", "! "):
        index = cleaned.find(marker)
        if index != -1:
            best = min(best, index + 1)
    return cleaned[:best].strip()


def _home_directories() -> set[pathlib.Path]:
    homes: set[pathlib.Path] = set()
    try:
        homes.add(pathlib.Path.home().resolve())
    except (OSError, RuntimeError):
        pass
    if os.name == "posix":
        try:
            import pwd

            homes.add(pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir).resolve())
        except (ImportError, KeyError, OSError, RuntimeError):
            pass
    elif os.name == "nt":
        drive = os.environ.get("HOMEDRIVE")
        path = os.environ.get("HOMEPATH")
        if drive and path:
            try:
                homes.add(pathlib.Path(drive + path).resolve())
            except (OSError, RuntimeError):
                pass
    return homes


def _workspace_root(repo_root: str | os.PathLike[str] = REPO_ROOT) -> pathlib.Path | None:
    root = pathlib.Path(repo_root).resolve()
    for folder in (root, *root.parents):
        if (folder / ".openbot").is_dir():
            return folder
    homes = _home_directories()
    for folder in (root, *root.parents):
        if folder.name == "developer" and folder.parent not in homes:
            return folder.parent
    for folder in (root, *root.parents):
        if folder in homes or folder.parent.name.casefold() != "agents":
            continue
        if (folder / ".agents").is_dir() or (folder / ".claude").is_dir():
            return folder
    return None


def _workspace_relative_path(
    path: str | os.PathLike[str], repo_root: str | os.PathLike[str] = REPO_ROOT
) -> str | None:
    root = _workspace_root(repo_root)
    if root is None:
        return None
    try:
        return pathlib.Path(path).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return None


def _skill_install_steps(item: dict[str, Any]) -> list[str]:
    source = item.get("workspace_relative_path") or f"<workspace-relative path to {item['path']}>"
    slug = item["slug"]
    return [
        f"Call openbot.list_local_skills and look for slug {slug}.",
        "If it is absent, call openbot.create_skill with "
        f'{{"sourcePath": "{source}"}}; this saves it to the shared local skill '
        "library and installs it for this agent.",
        "If it is present, call openbot.read_local_skill to read its skillId and "
        "version, then call openbot.revise_skill with skillId, "
        f'expectedRevision=version and sourcePath "{source}" to publish this repo version.',
        "For another agent, call openbot.install_local_skill with agentId, skillId "
        "and revision; never copy files.",
        "To remove an installed skill, call openbot.uninstall_skill; never delete "
        "folders under .agents/skills or .claude/skills by hand.",
    ]


def _install_guidance(item: dict[str, Any] | None = None) -> dict[str, Any]:
    if item is not None:
        steps = _skill_install_steps(item)
        source = item.get("workspace_relative_path")
    else:
        steps = [
            "Run python3 bootstrap.py install-guide <slug> --json for one skill.",
            "Call openbot.list_local_skills and match the skill slug.",
            "If absent, call openbot.create_skill with sourcePath set to the skill "
            "folder relative to this agent workspace; it saves to the shared local "
            "skill library and installs it for this agent.",
            "If present, call openbot.read_local_skill for skillId and version, then "
            "call openbot.revise_skill with expectedRevision=version and the same "
            "sourcePath.",
            "For another agent, call openbot.install_local_skill with agentId, "
            "skillId and revision; never copy files.",
            "To remove an installed skill, call openbot.uninstall_skill; never "
            "delete folders under .agents/skills or .claude/skills by hand.",
        ]
        source = None
    return {
        "method": SKILL_INSTALL_METHOD,
        "automatic": False,
        "tools": list(SKILL_INSTALL_TOOLS),
        "never": list(SKILL_INSTALL_NEVER),
        "source_path": source,
        "refresh_command": "python3 bootstrap.py refresh-guide <slug> --json",
        "steps": steps,
    }


def _repo_checkout_path(repo_root: str | os.PathLike[str] = REPO_ROOT) -> str:
    return _workspace_relative_path(repo_root, repo_root) or REPO_WORKSPACE_PATH


def _git_remote_url(repo_root: str | os.PathLike[str] = REPO_ROOT) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    if not value:
        return None
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError:
        return value
    if parts.scheme in ("http", "https") and parts.username is not None:
        netloc = parts.hostname or ""
        if parts.port is not None:
            netloc += f":{parts.port}"
        value = urllib.parse.urlunsplit(
            (parts.scheme, netloc, parts.path, parts.query, parts.fragment)
        )
    return value or None


def _detected_repo_config(repo_root: str | os.PathLike[str] = REPO_ROOT) -> dict[str, str]:
    config: dict[str, str] = {"repo_path": _repo_checkout_path(repo_root)}
    url = _git_remote_url(repo_root)
    if url:
        config["repo_url"] = url
    return config


def _stored_repo_config(shared_root: str | os.PathLike[str] | None = None) -> dict[str, str]:
    try:
        raw = skill_config.read_raw(SLUG, shared_root)
    except (skill_config.ConfigMissing, paths.PathError, OSError):
        return {}
    result: dict[str, str] = {}
    for key in ("repo_url", "repo_path"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            result[key] = value.strip()
    return result


def _repo_info(
    shared_root: str | os.PathLike[str] | None = None,
    repo_root: str | os.PathLike[str] = REPO_ROOT,
) -> dict[str, str]:
    detected = _detected_repo_config(repo_root)
    stored = _stored_repo_config(shared_root)
    return {
        "repo_url": stored.get("repo_url") or detected.get("repo_url") or "",
        "repo_path": stored.get("repo_path")
        or detected.get("repo_path")
        or REPO_WORKSPACE_PATH,
    }


def _validate_repo_config(key: str, value: Any) -> str | None:
    if key == "repo_url":
        if not isinstance(value, str):
            return "repo_url must be a single non-empty URL string"
        text = value.strip()
        if not text or any(ch.isspace() for ch in text):
            return "repo_url must be a single non-empty URL string"
        if text.startswith("-"):
            return "repo_url must not start with '-'"
        if any(ch in text for ch in ("\n", "\r", ";", "&", "|", "`", "$")):
            return "repo_url contains unsafe shell characters"
        if text.startswith("git@"):
            if not re.fullmatch(r"git@[A-Za-z0-9._-]+:[A-Za-z0-9._/@-]+", text):
                return "repo_url has invalid SSH remote syntax"
            return None
        try:
            parsed = urllib.parse.urlsplit(text)
        except ValueError:
            return "repo_url is not a valid URL"
        if parsed.scheme.lower() not in ("https", "http", "ssh", "git") or not parsed.netloc:
            return "unsupported repo_url scheme"
        if parsed.username is not None or parsed.password is not None:
            return "repo_url must not contain credentials"
    elif key == "repo_path":
        if not isinstance(value, str):
            return "repo_path must be a single safe path string"
        text = value.strip()
        if not text or text.startswith("-") or any(ch in text for ch in ("\n", "\r", ";", "&", "|", "`", "$")):
            return "repo_path must be a single safe path string"
    return None


def _repo_refresh_steps(repo_info: dict[str, str]) -> list[str]:
    repo_path = repo_info.get("repo_path") or REPO_WORKSPACE_PATH
    repo_url = repo_info.get("repo_url") or ""
    if repo_url:
        clone_step = (
            "From your agent workspace, if the checkout is missing run: "
            f"git clone -- {shlex.quote(repo_url)} {shlex.quote(repo_path)}"
        )
    else:
        clone_step = (
            "From your agent workspace, if the checkout is missing clone the "
            f"openbot-generic-skills repository into {repo_path} from its remote URL "
            "(set repo_url in the host config with: "
            "python3 bootstrap.py setup --repo-url <url>)"
        )
    return [
        clone_step,
        f"In {repo_path} run git status --short; when the checkout is clean run "
        "git pull --ff-only. If there are local changes or the pull cannot fast-forward, "
        "stop and report what blocks it without discarding local changes.",
        f"From {repo_path} run python3 bootstrap.py to update the shared openbot_skillkit "
        "and repository state on this host.",
    ]


def _skill_refresh_steps(item: dict[str, Any]) -> list[str]:
    source = item.get("workspace_relative_path") or f"<workspace-relative path to {item['path']}>"
    slug = item["slug"]
    return [
        f"Call openbot.list_local_skills and look for slug {slug}.",
        "If it is absent, call openbot.create_skill with "
        f'{{"sourcePath": "{source}"}}; this saves the repo version to the shared '
        "local skill library and installs it for this agent.",
        "If it is present, call openbot.read_local_skill to read its skillId and "
        "version, then call openbot.revise_skill with skillId, "
        f'expectedRevision=version and sourcePath "{source}" to publish the repo '
        "version and install it for this agent only.",
        "For another agent, call openbot.install_local_skill with agentId, skillId "
        "and the new revision; never copy files.",
        "Report the repo skill version and new revision; never edit or copy files "
        "under .agents/skills or .claude/skills by hand.",
    ]


def _refresh_guidance(
    item: dict[str, Any] | None, repo_info: dict[str, str]
) -> dict[str, Any]:
    if item is not None:
        steps = _skill_refresh_steps(item)
        source = item.get("workspace_relative_path")
    else:
        steps = [
            "Run python3 bootstrap.py refresh-guide <slug> --json for one skill.",
            "Follow the repo refresh steps to pull and run bootstrap.py.",
            "Call openbot.list_local_skills and match the skill slug.",
            "If absent, call openbot.create_skill with the workspace-relative "
            "sourcePath; if present, call openbot.read_local_skill for skillId and "
            "version, then openbot.revise_skill with expectedRevision=version and "
            "the same sourcePath to publish the repo version and install it for this "
            "agent only.",
            "For another agent, call openbot.install_local_skill with agentId, "
            "skillId and the new revision; never copy files.",
            "Never edit or copy files under .agents/skills or .claude/skills by hand.",
        ]
        source = None
    return {
        "method": SKILL_INSTALL_METHOD,
        "automatic": False,
        "tools": list(SKILL_INSTALL_TOOLS),
        "never": list(SKILL_INSTALL_NEVER),
        "repo_path": repo_info.get("repo_path") or REPO_WORKSPACE_PATH,
        "repo_url": repo_info.get("repo_url") or None,
        "repo_steps": _repo_refresh_steps(repo_info),
        "source_path": source,
        "steps": steps,
    }


def _describe_skill(skill_dir: pathlib.Path, repo_root: pathlib.Path) -> dict[str, Any]:
    script = skill_dir / "scripts" / "skill.py"
    if not script.is_file():
        return {}
    env = dict(os.environ)
    env.pop("OPENBOT_SKILLKIT_PATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "describe"],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def build_catalog(repo_root: str | os.PathLike[str] = REPO_ROOT) -> list[dict[str, Any]]:
    """Scan ``skills/*/SKILL.md`` and return entries in recommended install order."""
    root = pathlib.Path(repo_root)
    skills_dir = root / "skills"
    entries: list[dict[str, Any]] = []
    if not skills_dir.is_dir():
        return entries
    for child in sorted(skills_dir.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            continue
        skill_md = child / "SKILL.md"
        if not skill_md.is_file():
            continue
        try:
            front = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        except OSError:
            front = {}
        described = _describe_skill(child, root)
        slug = child.name
        order = 1000
        raw_order = front.get("order")
        if raw_order:
            try:
                order = int(raw_order)
            except ValueError:
                order = 1000
        commands = described.get("commands")
        if not isinstance(commands, dict):
            commands = {}
        summary = (
            described.get("summary")
            or front.get("summary")
            or _first_sentence(front.get("description", ""))
        )
        entry: dict[str, Any] = {
            "slug": slug,
            "name": described.get("name") or front.get("name") or slug,
            "version": described.get("version") or front.get("version"),
            "summary": summary,
            "commands": commands,
            "order": order,
            "path": f"skills/{slug}",
            "absolute_path": str(child.resolve()),
            "workspace_relative_path": _workspace_relative_path(child.resolve(), root),
        }
        entry["install_steps"] = _skill_install_steps(entry)
        entries.append(entry)
    entries.sort(key=lambda item: (int(item["order"]), str(item["slug"])))
    return entries


def _skillkit_summary(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": bool(result.get("ok")),
        "status": result.get("status"),
        "version": result.get("version"),
        "skillkit_api": result.get("skillkit_api"),
        "path": result.get("path"),
        "shared_root": result.get("shared_root"),
        "manifest_path": result.get("manifest_path"),
        "files": result.get("files", 0),
        "up_to_date": bool(result.get("up_to_date")),
        "problems": list(result.get("problems") or []),
    }


def _repo_state(shared_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    config_path = paths.config_path(SLUG, shared_root)
    manifest_file = paths.manifest_path(SLUG, shared_root)
    problems: list[str] = []
    configured = False
    try:
        skill_config.read_raw(SLUG, shared_root)
    except skill_config.ConfigMissing as exc:
        problems.append(str(exc))
    manifest, manifest_error = skill_config.read_manifest(SLUG, shared_root)
    if manifest_error:
        problems.append(manifest_error)
    if not problems:
        configured = manifest is not None
    return {
        "configured": configured,
        "config": str(config_path),
        "manifest": str(manifest_file),
        "problems": problems,
    }


def _skill_functions(entry: dict[str, Any]) -> list[str]:
    commands = entry.get("commands")
    if not isinstance(commands, dict):
        return []
    return [str(name) for name in commands.keys()]


def _table_cell(value: Any, limit: int | None = None) -> str:
    text = " ".join(str(value if value is not None else "").split())
    if limit and len(text) > limit:
        cut = text[: limit - 3].rsplit(" ", 1)[0].rstrip(" ,;:")
        text = f"{cut or text[: limit - 3]}..."
    text = text.replace("|", "\\|")
    return text or "-"


def _markdown_table(
    headers: list[str],
    rows: list[list[Any]],
    *,
    limit: int | None = None,
) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append(
            "| " + " | ".join(_table_cell(cell, limit) for cell in row) + " |"
        )
    return lines


def _catalog_lines(skills: list[dict[str, Any]]) -> list[str]:
    if not skills:
        return ["skills in this repo: none"]
    lines = ["skills in this repo (recommended install order):"]
    rows = [
        [
            index,
            item.get("slug"),
            item.get("version") or "-",
            item.get("summary") or item.get("description") or "-",
        ]
        for index, item in enumerate(skills, 1)
    ]
    lines.extend(
        _markdown_table(["#", "Skill", "Version", "Description"], rows, limit=110)
    )
    lines.append(
        "install/refresh: OpenBot local skill tools only; run python3 bootstrap.py "
        "install-guide <slug> --json or python3 bootstrap.py refresh-guide <slug> --json "
        "(never copy into .agents/skills or .claude/skills)"
    )
    return lines


def _report_lines(payload: dict[str, Any]) -> list[str]:
    status = payload.get("status")
    if status == "ready":
        lines = ["ready: openbot-generic-skills is set up"]
    else:
        lines = [f"not ready: {status}"]
    skillkit = payload.get("skillkit") or {}
    if skillkit.get("ok"):
        if skillkit.get("up_to_date"):
            state = "up to date"
        else:
            state = f"{skillkit.get('status')}; run python3 bootstrap.py"
        lines.append(
            f"shared library: openbot_skillkit {skillkit.get('version')} "
            f"at {skillkit.get('path')} ({state})"
        )
    elif skillkit.get("status") == "not_installed":
        lines.append(
            f"shared library: not installed at {skillkit.get('path')}; run python3 bootstrap.py"
        )
    else:
        problems = "; ".join(skillkit.get("problems") or []) or str(skillkit.get("status"))
        lines.append(f"shared library: problem: {problems}")
    repo_config = payload.get("repo_config") or {}
    if repo_config:
        repo_url = repo_config.get("repo_url") or "not configured; run python3 bootstrap.py setup --repo-url <url>"
        lines.append(f"repo url: {repo_url}")
        lines.append(f"repo path: {repo_config.get('repo_path') or REPO_WORKSPACE_PATH}")
    repo_state = payload.get("repo_state")
    if repo_state and not repo_state.get("configured") and skillkit.get("ok"):
        lines.append("repo setup: not configured; run python3 bootstrap.py")
    lines.append("skills installed automatically: none")
    lines.append(
        "skill install method: OpenBot local skill tools only (openbot.create_skill or "
        "openbot.revise_skill with the workspace-relative skill folder); never copy files "
        "into .agents/skills or .claude/skills"
    )
    lines.append("installed vs repo inventory: run python3 bootstrap.py availability --json")
    lines.extend(_catalog_lines(list(payload.get("skills") or [])))
    next_value = payload.get("next")
    if isinstance(next_value, str) and next_value:
        lines.append(f"next: {next_value}")
    elif isinstance(next_value, list):
        for step in next_value:
            lines.append(f"next: {step}")
    return lines


def _repo_fingerprint(repo_root: str | os.PathLike[str] = REPO_ROOT) -> str:
    root = pathlib.Path(repo_root)
    entries: list[dict[str, str]] = []
    bases = [root / "lib" / "openbot_skillkit", root / "skills"]
    for base in bases:
        if not base.is_dir():
            continue
        for current, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(name for name in dirnames if name != "__pycache__")
            for filename in sorted(filenames):
                path = pathlib.Path(current) / filename
                if path.suffix in (".pyc", ".pyo") or filename in (".DS_Store", "Thumbs.db"):
                    continue
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    rel = path.relative_to(root).as_posix()
                except ValueError:
                    continue
                try:
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                except OSError:
                    digest = "unreadable"
                entries.append({"path": rel, "sha256": digest})
    return gates.fingerprint(entries)


def _report_payload(
    *,
    status: str,
    ready: bool,
    skillkit: dict[str, Any],
    repo_state: dict[str, Any],
    repo_config: dict[str, str],
    skills: list[dict[str, Any]],
    next_value: str | list[str],
    problems: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "ok": ready,
        "status": status,
        "ready": ready,
        "root": str(REPO_ROOT),
        "skillkit": skillkit,
        "repo_state": repo_state,
        "repo_config": repo_config,
        "skills": skills,
        "recommended_install_order": [item["slug"] for item in skills],
        "skills_installed_by_bootstrap": [],
        "install_guidance": _install_guidance(),
        "problems": list(problems or []),
        "next": next_value,
    }


def cmd_describe(_args: Any) -> int:
    catalog = build_catalog(REPO_ROOT)
    payload = {
        "name": SLUG,
        "version": VERSION,
        "summary": SUMMARY,
        "kind": "skill-collection",
        "requires_config": False,
        "config_keys": ["repo_url", "repo_path"],
        "automatic_skill_install": False,
        "commands": COMMANDS,
        "install_guidance": _install_guidance(),
        "skills": catalog,
        "recommended_install_order": [item["slug"] for item in catalog],
        "skillkit": {
            "api": SKILLKIT_API,
            "version": SKILLKIT_VERSION,
            "source": "repo",
            "path": str(LIB_DIR),
        },
        "exit_codes": EXIT_CODES,
    }
    console.print_json(payload)
    return console.EXIT_OK


def cmd_setup(args: Any) -> int:
    try:
        paths.shared_root(args.shared_root)
    except paths.PathError as exc:
        return _shared_root_ask(args, "setup", exc)
    provided: dict[str, Any] = {}
    if getattr(args, "repo_url", None) is not None:
        provided["repo_url"] = args.repo_url.strip()
    if getattr(args, "repo_path", None) is not None:
        provided["repo_path"] = args.repo_path.strip()
    for key, value in provided.items():
        if value:
            error = _validate_repo_config(key, value)
            if error:
                console.emit(
                    args.json,
                    {"status": "invalid_value", "field": key, "error": error},
                    f"invalid {key}: {error}",
                )
                return console.EXIT_ERROR
    dry_run = bool(getattr(args, "dry_run", False))
    try:
        install_result = (
            install_mod.status(shared_root=args.shared_root)
            if dry_run
            else install_mod.install(shared_root=args.shared_root)
        )
    except (install_mod.InstallError, OSError) as exc:
        return _error(args, str(exc))
    skillkit = _skillkit_summary(install_result)
    catalog = build_catalog(REPO_ROOT)
    detected = _detected_repo_config(REPO_ROOT)

    def readiness(_cfg: dict[str, Any]) -> dict[str, Any]:
        repo_state = _repo_state(args.shared_root)
        repo_config = _repo_info(args.shared_root)
        needs_install = not install_result.get("ok") or not install_result.get("up_to_date")
        needs_config = not repo_state.get("configured")
        skillkit_dir = paths.shared_root(args.shared_root) / install_mod.ROOT_NAME
        extra_writes: list[str] = []
        if dry_run and needs_install:
            extra_writes = [
                str(skillkit_dir / "lib" / "openbot_skillkit"),
                str(skillkit_dir / "install.json"),
            ]
        if dry_run and needs_install:
            status_label = (
                "would_install" if install_result.get("status") == "not_installed" else "would_update"
            )
        elif dry_run and needs_config:
            status_label = "would_configure"
        else:
            status_label = "ready"
        details = _report_payload(
            status=status_label,
            ready=True,
            skillkit=skillkit,
            repo_state=repo_state,
            repo_config=repo_config,
            skills=catalog,
            next_value=NEXT_REPORT,
        )
        if extra_writes:
            details["would_write"] = extra_writes
        line = "\n".join(_report_lines(details))
        if dry_run and needs_install:
            line = (
                f"dry-run: {status_label} openbot_skillkit into {skillkit_dir}\n" + line
            )
        return {"ready": True, "status": status_label, "details": details, "line": line}

    return setup_mod.run_setup(
        SLUG,
        defaults=detected,
        provided=provided,
        required=(),
        shared_root=args.shared_root,
        as_json=args.json,
        validate=_validate_repo_config,
        readiness=readiness,
        dry_run=dry_run,
    )


def cmd_status(args: Any) -> int:
    try:
        paths.shared_root(args.shared_root)
    except paths.PathError as exc:
        return _shared_root_ask(args, "status", exc)
    try:
        status_result = install_mod.status(shared_root=args.shared_root)
    except (install_mod.InstallError, OSError) as exc:
        return _error(args, str(exc))
    skillkit = _skillkit_summary(status_result)
    catalog = build_catalog(REPO_ROOT)
    repo_state = _repo_state(args.shared_root)
    repo_config = _repo_info(args.shared_root)
    problems = list(skillkit.get("problems") or [])

    if not status_result.get("ok"):
        if status_result.get("status") == "not_installed":
            status = "not_installed"
            code = console.EXIT_NEEDS_INPUT
        else:
            status = "invalid"
            code = console.EXIT_ERROR
        next_value: str | list[str] = ["run: python3 bootstrap.py"]
    elif not status_result.get("up_to_date"):
        status = "out_of_date"
        code = console.EXIT_NEEDS_INPUT
        next_value = ["run: python3 bootstrap.py"]
    elif not repo_state["configured"]:
        status = "setup_required"
        code = console.EXIT_NEEDS_INPUT
        problems.extend(repo_state.get("problems") or ["repo setup missing"])
        next_value = ["run: python3 bootstrap.py"]
    else:
        status = "ready"
        code = console.EXIT_OK
        next_value = NEXT_REPORT

    ready = status == "ready"
    payload = _report_payload(
        status=status,
        ready=ready,
        skillkit=skillkit,
        repo_state=repo_state,
        repo_config=repo_config,
        skills=catalog,
        next_value=next_value,
        problems=problems,
    )
    console.emit(args.json, payload, "\n".join(_report_lines(payload)))
    return code


def _skill_folder_hashes(folder: pathlib.Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not folder.is_dir():
        return hashes
    for current, dirnames, filenames in os.walk(folder, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if name != "__pycache__")
        for filename in sorted(filenames):
            if filename.endswith((".pyc", ".pyo")) or filename in (".DS_Store", "Thumbs.db"):
                continue
            path = pathlib.Path(current) / filename
            if path.is_symlink() or not path.is_file():
                continue
            try:
                rel = path.relative_to(folder).as_posix()
                hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
    return hashes


def _lock_skill_entries(data: Any) -> dict[str, dict[str, Any]]:
    raw = data.get("skills") if isinstance(data, dict) else None
    entries: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("skillId", key)
                entries.append(item)
    elif isinstance(raw, list):
        entries = [dict(item) for item in raw if isinstance(item, dict)]
    result: dict[str, dict[str, Any]] = {}
    for item in entries:
        slug = item.get("slug") or item.get("name")
        if not isinstance(slug, str) or not slug:
            continue
        files = item.get("files")
        result[slug] = {
            "slug": slug,
            "name": item.get("name") or slug,
            "skill_id": item.get("skillId") or item.get("id"),
            "version": item.get("version"),
            "version_id": item.get("versionId"),
            "description": item.get("description") or "",
            "files": files if isinstance(files, dict) else None,
        }
    return result


def _availability_payload(
    workspace: str | os.PathLike[str] | None = None,
    lock_file: str | os.PathLike[str] | None = None,
    repo_root: str | os.PathLike[str] = REPO_ROOT,
) -> tuple[dict[str, Any], int]:
    if lock_file:
        lock_path = pathlib.Path(lock_file).expanduser().resolve()
        if workspace:
            workspace_path: pathlib.Path | None = pathlib.Path(workspace).expanduser().resolve()
        elif lock_path.parent.name == ".openbot":
            workspace_path = lock_path.parent.parent
        else:
            workspace_path = lock_path.parent
    else:
        if workspace:
            workspace_path = pathlib.Path(workspace).expanduser().resolve()
        else:
            workspace_path = _workspace_root(repo_root)
        if workspace_path is None:
            ask = (
                "where is the agent workspace holding .openbot/skills-lock.json? "
                "Run: python3 bootstrap.py availability --workspace <workspace path>"
            )
            return (
                {
                    "ok": False,
                    "status": "workspace_needed",
                    "ask": ask,
                    "next": ["pass --workspace <workspace path> or --lock <skills-lock.json path>"],
                },
                console.EXIT_NEEDS_INPUT,
            )
        lock_path = workspace_path / ".openbot" / "skills-lock.json"
    if not lock_path.is_file():
        ask = (
            f"no skills-lock.json found at {lock_path}; pass the agent workspace with "
            "--workspace <workspace path> or the lock file with --lock <path>"
        )
        return (
            {
                "ok": False,
                "status": "lock_missing",
                "workspace": str(workspace_path) if workspace_path else None,
                "lock_file": str(lock_path),
                "ask": ask,
                "next": ["pass --workspace <workspace path> or --lock <skills-lock.json path>"],
            },
            console.EXIT_NEEDS_INPUT,
        )
    try:
        lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return (
            {
                "ok": False,
                "status": "invalid_lock",
                "workspace": str(workspace_path) if workspace_path else None,
                "lock_file": str(lock_path),
                "error": f"skills-lock.json is not valid JSON: {exc}",
            },
            console.EXIT_ERROR,
        )
    if not isinstance(lock_data, dict) or not isinstance(lock_data.get("skills"), (dict, list)):
        return (
            {
                "ok": False,
                "status": "invalid_lock",
                "workspace": str(workspace_path) if workspace_path else None,
                "lock_file": str(lock_path),
                "error": "skills-lock.json must hold a skills object or list",
            },
            console.EXIT_ERROR,
        )
    installed = _lock_skill_entries(lock_data)
    catalog = build_catalog(repo_root)
    repo_skills: list[dict[str, Any]] = []
    not_installed: list[dict[str, Any]] = []
    installed_matching: list[dict[str, Any]] = []
    installed_different: list[dict[str, Any]] = []
    repo_slugs: set[str] = set()
    for item in catalog:
        slug = str(item["slug"])
        repo_slugs.add(slug)
        base = {
            "slug": slug,
            "name": item.get("name") or slug,
            "version": item.get("version"),
            "summary": item.get("summary") or "",
            "path": item.get("path"),
            "workspace_relative_path": item.get("workspace_relative_path"),
        }
        entry = installed.get(slug) or installed.get(str(item.get("name") or ""))
        if entry is None:
            record = {**base, "installed": False, "install_state": "not_installed"}
            repo_skills.append({**record, "matches_repo_source": None})
            not_installed.append(record)
            continue
        matches = _skill_folder_hashes(pathlib.Path(str(item["absolute_path"]))) == (
            entry.get("files") or {}
        )
        installed_record = {
            **base,
            "installed": True,
            "skill_id": entry.get("skill_id"),
            "installed_revision": entry.get("version"),
            "installed_version_id": entry.get("version_id"),
            "matches_repo_source": matches,
        }
        if matches:
            record = {**installed_record, "install_state": "installed_from_repo"}
            installed_matching.append(record)
        else:
            record = {**installed_record, "install_state": "installed_different_source"}
            installed_different.append(record)
        repo_skills.append(record)
    other_installed: list[dict[str, Any]] = []
    for slug, entry in sorted(installed.items()):
        if slug in repo_slugs:
            continue
        other_installed.append(
            {
                "slug": slug,
                "name": entry.get("name") or slug,
                "skill_id": entry.get("skill_id"),
                "installed_revision": entry.get("version"),
                "installed_version_id": entry.get("version_id"),
                "description": entry.get("description") or "",
            }
        )
    payload = {
        "ok": True,
        "status": "ok",
        "name": SLUG,
        "workspace": str(workspace_path) if workspace_path else None,
        "lock_file": str(lock_path),
        "repo_skills": repo_skills,
        "recommended_install_order": [str(item["slug"]) for item in catalog],
        "not_installed": not_installed,
        "not_installed_slugs": [str(item["slug"]) for item in not_installed],
        "installed_matching": installed_matching,
        "installed_matching_slugs": [str(item["slug"]) for item in installed_matching],
        "installed_different": installed_different,
        "installed_different_slugs": [str(item["slug"]) for item in installed_different],
        "other_installed": other_installed,
        "other_installed_slugs": [str(item["slug"]) for item in other_installed],
        "summary": (
            f"{len(repo_skills)} repo skill(s): {len(not_installed)} not installed, "
            f"{len(installed_matching)} installed from this repo, "
            f"{len(installed_different)} installed but behind/differs from repo"
        ),
        "next": (
            "relay the repo skills table in recommended order with descriptions, never as "
            "a comma-separated list; if any installed skill is behind/differs from this repo, "
            "explicitly ask the owner for confirmation to refresh those installed skills with "
            "refresh-guide; use OpenBot local skill tools for install or refresh; never copy files"
        ),
    }
    return payload, console.EXIT_OK


_AVAILABILITY_STATES = {
    "not_installed": "not installed",
    "installed_from_repo": "installed from this repo checkout",
    "installed_different_source": (
        "installed, behind/differs from repo (refresh to update)"
    ),
}


def _availability_lines(payload: dict[str, Any]) -> list[str]:
    lines = [
        f"workspace: {payload.get('workspace') or '-'}",
        f"skills-lock: {payload.get('lock_file') or '-'}",
    ]
    repo_skills = list(payload.get("repo_skills") or [])
    if repo_skills:
        lines.append("repo skills (recommended install order):")
        rows = []
        for index, item in enumerate(repo_skills, 1):
            state = str(item.get("install_state") or "")
            rows.append(
                [
                    index,
                    item.get("slug"),
                    item.get("version") or "-",
                    _AVAILABILITY_STATES.get(state, state or "-"),
                    item.get("summary") or item.get("description") or "-",
                ]
            )
        lines.extend(
            _markdown_table(
                ["#", "Skill", "Version", "Install state", "Description"],
                rows,
                limit=110,
            )
        )
    else:
        lines.append("repo skills (recommended install order): none")
    other = list(payload.get("other_installed") or [])
    if other:
        lines.append("other installed skills outside this repo:")
        other_rows = [
            [
                item.get("slug") or item.get("name"),
                item.get("installed_revision")
                if item.get("installed_revision") is not None
                else "-",
                item.get("description") or item.get("summary") or "-",
            ]
            for item in other
        ]
        lines.extend(
            _markdown_table(
                ["Skill", "Revision", "Description"], other_rows, limit=110
            )
        )
    lines.append(str(payload.get("summary") or ""))
    lines.append(f"next: {payload.get('next')}")
    return lines


def cmd_catalog(args: Any) -> int:
    catalog = build_catalog(REPO_ROOT)
    payload = {
        "ok": True,
        "name": SLUG,
        "skills": catalog,
        "recommended_install_order": [item["slug"] for item in catalog],
        "skills_installed_by_bootstrap": [],
        "install_guidance": _install_guidance(),
    }
    console.emit(args.json, payload, "\n".join(_catalog_lines(catalog)))
    return console.EXIT_OK


def cmd_availability(args: Any) -> int:
    payload, code = _availability_payload(
        workspace=getattr(args, "workspace", None),
        lock_file=getattr(args, "lock", None),
    )
    if payload.get("ok"):
        console.emit(args.json, payload, "\n".join(_availability_lines(payload)))
    else:
        line = f"ASK: {payload['ask']}" if payload.get("ask") else f"error: {payload.get('error')}"
        if args.json:
            console.print_json(payload)
        else:
            print(line)
    return code


def cmd_install_guide(args: Any) -> int:
    catalog = build_catalog(REPO_ROOT)
    requested = getattr(args, "slug", None)
    if requested:
        selected = [
            item for item in catalog if item["slug"] == requested or item.get("name") == requested
        ]
        if not selected:
            return _error(args, f"unknown skill: {requested}; run: python3 bootstrap.py catalog")
    else:
        selected = catalog
    items = [
        {
            "slug": item["slug"],
            "name": item.get("name"),
            "version": item.get("version"),
            "folder": item["path"],
            "absolute_path": item.get("absolute_path"),
            "workspace_relative_path": item.get("workspace_relative_path"),
            "steps": _skill_install_steps(item),
        }
        for item in selected
    ]
    guidance = _install_guidance(selected[0] if len(selected) == 1 else None)
    payload: dict[str, Any] = {
        "ok": True,
        "name": SLUG,
        "method": SKILL_INSTALL_METHOD,
        "automatic": False,
        "never": list(SKILL_INSTALL_NEVER),
        "skills": items,
        "guidance": guidance,
        "next": "use OpenBot local skill tools; never copy files into .agents/skills or .claude/skills",
    }
    if len(items) == 1:
        payload["slug"] = items[0]["slug"]
        payload["source_path"] = items[0]["workspace_relative_path"]
    lines = [
        "install with OpenBot local skill tools only; never copy files into "
        ".agents/skills or .claude/skills"
    ]
    for item in items:
        version = f" (v{item['version']})" if item.get("version") else ""
        lines.append(f"skill: {item['slug']}{version}")
        if item.get("workspace_relative_path"):
            lines.append(f"sourcePath (workspace-relative): {item['workspace_relative_path']}")
        else:
            lines.append(
                "sourcePath: use the folder path inside your agent workspace: "
                f"{item.get('absolute_path') or item['folder']}"
            )
        for index, step in enumerate(item["steps"], 1):
            lines.append(f"  {index}. {step}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_OK


def cmd_refresh_guide(args: Any) -> int:
    catalog = build_catalog(REPO_ROOT)
    repo_info = _repo_info(getattr(args, "shared_root", None))
    requested = getattr(args, "slug", None)
    if requested:
        selected = [
            item for item in catalog if item["slug"] == requested or item.get("name") == requested
        ]
        if not selected:
            return _error(args, f"unknown skill: {requested}; run: python3 bootstrap.py catalog")
    else:
        selected = catalog
    items = [
        {
            "slug": item["slug"],
            "name": item.get("name"),
            "version": item.get("version"),
            "folder": item["path"],
            "absolute_path": item.get("absolute_path"),
            "workspace_relative_path": item.get("workspace_relative_path"),
            "steps": _skill_refresh_steps(item),
        }
        for item in selected
    ]
    guidance = _refresh_guidance(selected[0] if len(selected) == 1 else None, repo_info)
    payload: dict[str, Any] = {
        "ok": True,
        "name": SLUG,
        "method": SKILL_INSTALL_METHOD,
        "automatic": False,
        "never": list(SKILL_INSTALL_NEVER),
        "repo": {
            "path": repo_info.get("repo_path") or REPO_WORKSPACE_PATH,
            "absolute_path": str(REPO_ROOT),
            "url": repo_info.get("repo_url") or None,
            "configured": bool(repo_info.get("repo_url")),
            "steps": _repo_refresh_steps(repo_info),
        },
        "skills": items,
        "guidance": guidance,
        "next": "pull the repo, run python3 bootstrap.py, then use OpenBot local skill "
        "tools; never copy files into .agents/skills or .claude/skills",
    }
    if len(items) == 1:
        payload["slug"] = items[0]["slug"]
        payload["skill_version"] = items[0]["version"]
        payload["source_path"] = items[0]["workspace_relative_path"]
    repo_label = payload["repo"]["path"]
    if payload["repo"]["url"]:
        repo_label += f" ({payload['repo']['url']})"
    else:
        repo_label += (
            " (repo_url not configured; run python3 bootstrap.py "
            "setup --repo-url <url>)"
        )
    lines = [
        "refresh with OpenBot local skill tools only; never copy files into "
        ".agents/skills or .claude/skills",
        f"repo: {repo_label}",
    ]
    for index, step in enumerate(payload["repo"]["steps"], 1):
        lines.append(f"  {index}. {step}")
    for item in items:
        version = f" (v{item['version']})" if item.get("version") else ""
        lines.append(f"skill: {item['slug']}{version}")
        if item.get("workspace_relative_path"):
            lines.append(f"sourcePath (workspace-relative): {item['workspace_relative_path']}")
        else:
            lines.append(
                "sourcePath: use the folder path inside your agent workspace: "
                f"{item.get('absolute_path') or item['folder']}"
            )
        for index, step in enumerate(item["steps"], 1):
            lines.append(f"  {index}. {step}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_OK


def cmd_gate(args: Any) -> int:
    try:
        paths.shared_root(args.shared_root)
    except paths.PathError:
        print(json.dumps({"wakeAgent": True, "reason": "shared_root_needed"}, ensure_ascii=True))
        return console.EXIT_OK
    try:
        status_result = install_mod.status(shared_root=args.shared_root)
    except (install_mod.InstallError, OSError):
        print(json.dumps({"wakeAgent": True, "reason": "skillkit_status_error"}, ensure_ascii=True))
        return console.EXIT_OK
    repo_state = _repo_state(args.shared_root)
    catalog = build_catalog(REPO_ROOT)
    blockers: list[str] = []
    if not status_result.get("ok"):
        if status_result.get("status") == "not_installed":
            blockers.append("skillkit_not_installed")
        else:
            blockers.append("skillkit_invalid")
    elif not status_result.get("up_to_date"):
        blockers.append("skillkit_out_of_date")
    if not repo_state["configured"]:
        blockers.append("setup_required")
    fp_payload = {
        "repo": _repo_fingerprint(REPO_ROOT),
        "skillkit": {
            "status": status_result.get("status"),
            "version": status_result.get("version"),
            "skillkit_api": status_result.get("skillkit_api"),
            "up_to_date": bool(status_result.get("up_to_date")),
        },
        "skills": [
            {
                "slug": item["slug"],
                "version": item.get("version"),
                "summary": item.get("summary"),
                "commands": sorted(_skill_functions(item)),
            }
            for item in catalog
        ],
    }
    gates.run_gate(
        SLUG,
        "gate",
        fingerprint_value=gates.fingerprint(fp_payload),
        blockers=blockers,
        force=args.force,
        read_only=args.dry_run,
        shared_root=args.shared_root,
        detail={
            "skillkit_version": status_result.get("version"),
            "skills": [item["slug"] for item in catalog],
        },
    )
    return console.EXIT_OK


def cmd_doctor(args: Any) -> int:
    repo_config = _stored_repo_config(getattr(args, "shared_root", None))
    payload = doctor_mod.check_repository(REPO_ROOT, repo_config=repo_config)
    console.emit(args.json, payload, doctor_mod.render_text(payload))
    return console.EXIT_OK if payload["ok"] else console.EXIT_ERROR


def cmd_audit(args: Any) -> int:
    try:
        log_path, entries = audit_mod.read_records(
            shared_root=args.shared_root,
            skill=args.skill or None,
            command=args.entry_command or None,
            since=args.since or None,
            limit=int(args.limit),
            failed_only=bool(args.failed_only),
        )
    except paths.PathError as exc:
        return console.emit_shared_root_ask(args.json, "audit", exc)
    except ValueError as exc:
        return console.emit_invalid(args.json, "since", str(exc))
    payload = {
        "ok": True,
        "log_path": str(log_path),
        "count": len(entries),
        "entries": entries,
    }
    console.emit(args.json, payload, audit_mod.render_table(log_path, entries))
    return console.EXIT_OK


def cmd_verify(args: Any) -> int:
    try:
        paths.shared_root(args.shared_root)
    except paths.PathError as exc:
        payload = {
            "ok": False,
            "status": "not_verified",
            "problems": [str(exc)],
            "next": ["pass --shared-root <Shared path> or run bootstrap.py from a host"],
        }
        line = f"not verified: {exc}"
        if args.json:
            console.print_json(payload)
        else:
            print(line)
        return console.EXIT_DIFF
    try:
        status_result = install_mod.status(shared_root=args.shared_root)
    except (install_mod.InstallError, OSError) as exc:
        return _error(args, str(exc))
    repo_state = _repo_state(args.shared_root)
    problems: list[str] = []
    if not status_result.get("ok"):
        problems.extend(
            status_result.get("problems") or [f"shared library {status_result.get('status')}"]
        )
    elif not status_result.get("up_to_date"):
        problems.append("shared library is out of date; run python3 bootstrap.py")
    if not repo_state["configured"]:
        problems.extend(repo_state.get("problems") or ["repo setup missing"])
    verified = (
        bool(status_result.get("ok"))
        and bool(status_result.get("up_to_date"))
        and bool(repo_state["configured"])
        and not problems
    )
    payload = {
        "ok": verified,
        "status": "verified" if verified else "not_verified",
        "root": str(REPO_ROOT),
        "skillkit": _skillkit_summary(status_result),
        "repo_state": repo_state,
        "repo_config": _repo_info(args.shared_root),
        "problems": problems,
        "next": [] if verified else ["run: python3 bootstrap.py"],
    }
    if verified:
        line = (
            f"verified: openbot-generic-skills setup and openbot_skillkit "
            f"{status_result.get('version')} are up to date"
        )
    else:
        line = "not verified: " + "; ".join(problems)
    console.emit(args.json, payload, line)
    return console.EXIT_OK if verified else console.EXIT_DIFF


def cmd_uninstall(args: Any) -> int:
    return uninstall_mod.uninstall(
        SLUG,
        shared_root=args.shared_root,
        yes=bool(args.yes and not args.dry_run),
        as_json=args.json,
    )


def cmd_selftest(_args: Any) -> int:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    commands: list[list[str]] = [
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]
    ]
    for item in build_catalog(REPO_ROOT):
        script = REPO_ROOT / item["path"] / "scripts" / "skill.py"
        if script.is_file():
            commands.append([sys.executable, str(script), "selftest"])
    commands.append([sys.executable, str(REPO_ROOT / "bootstrap.py"), "doctor"])
    for command in commands:
        proc = subprocess.run(command, cwd=str(REPO_ROOT), env=env)
        if proc.returncode != 0:
            return console.EXIT_ERROR
    return console.EXIT_OK


def _add_shared_args(child: console.Parser, *, json_flag: bool = True) -> None:
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    if json_flag:
        child.add_argument("--json", action="store_true")


def build_parser() -> console.Parser:
    parser = console.Parser(
        prog="bootstrap.py",
        description="openbot-generic-skills repository entry point (skill-like contract)",
        epilog=(
            "default command: setup | examples: python3 bootstrap.py | "
            "python3 bootstrap.py --shared-root /path/to/Shared | "
            "python3 bootstrap.py status --json | python3 bootstrap.py catalog"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    child = sub.add_parser("describe", help=COMMANDS["describe"])
    child.set_defaults(func=cmd_describe)

    child = sub.add_parser("setup", help=COMMANDS["setup"])
    _add_shared_args(child)
    child.add_argument(
        "--repo-url",
        help="host config repo_url (defaults to git remote origin when detected)",
    )
    child.add_argument(
        "--repo-path",
        help="host config repo_path (defaults to the workspace-relative checkout path)",
    )
    child.add_argument(
        "--dry-run",
        action="store_true",
        help="preview what setup would write without modifying host files",
    )
    child.set_defaults(func=cmd_setup)

    child = sub.add_parser("status", help=COMMANDS["status"])
    _add_shared_args(child)
    child.set_defaults(func=cmd_status)

    child = sub.add_parser("gate", help=COMMANDS["gate"])
    child.add_argument("--force", action="store_true", help="wake once regardless of state")
    child.add_argument(
        "--dry-run",
        action="store_true",
        help="report the decision without updating state",
    )
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.set_defaults(func=cmd_gate)

    child = sub.add_parser("doctor", help=COMMANDS["doctor"])
    _add_shared_args(child)
    child.set_defaults(func=cmd_doctor)

    child = sub.add_parser("audit", help=COMMANDS["audit"])
    child.add_argument("--skill", default="", help="filter by skill slug (or openbot-generic-skills)")
    child.add_argument("--entry-command", default="", help="filter by recorded command name")
    child.add_argument("--since", default="", help="lookback window (e.g. 30m, 2h, 7d, or ISO-8601)")
    child.add_argument("--limit", type=int, default=50, help="maximum entries to return (newest first)")
    child.add_argument("--failed-only", action="store_true", help="show only non-zero exit codes")
    _add_shared_args(child)
    child.set_defaults(func=cmd_audit)

    child = sub.add_parser("catalog", help=COMMANDS["catalog"])
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_catalog)

    child = sub.add_parser("availability", help=COMMANDS["availability"])
    child.add_argument(
        "--workspace",
        help="agent workspace holding .openbot/skills-lock.json",
    )
    child.add_argument("--lock", help="explicit path to skills-lock.json")
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_availability)

    child = sub.add_parser("install-guide", help=COMMANDS["install-guide"])
    child.add_argument("slug", nargs="?", help="skill slug to install through OpenBot local skill tools")
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_install_guide)

    child = sub.add_parser("refresh-guide", help=COMMANDS["refresh-guide"])
    child.add_argument("slug", nargs="?", help="skill slug to refresh through OpenBot local skill tools")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_refresh_guide)

    child = sub.add_parser("verify", help=COMMANDS["verify"])
    _add_shared_args(child)
    child.set_defaults(func=cmd_verify)

    child = sub.add_parser("uninstall", help=COMMANDS["uninstall"])
    mode = child.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true", help="delete the managed data folder")
    mode.add_argument("--dry-run", action="store_true", help="list files only (default)")
    _add_shared_args(child)
    child.set_defaults(func=cmd_uninstall)

    child = sub.add_parser("selftest", help=COMMANDS["selftest"])
    child.set_defaults(func=cmd_selftest)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        raw = ["setup"]
    elif raw[0] == "install":
        raw[0] = "setup"
    elif raw[0] not in KNOWN_COMMANDS and raw[0] not in ("-h", "--help"):
        raw = ["setup", *raw]
    parser = build_parser()
    args = parser.parse_args(raw)
    return audit_mod.run_audited(SLUG, args, raw)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
