#!/usr/bin/env python3
"""Single entry point for the fleet-sync skill.

Common commands: describe, setup, status, gate, verify, uninstall, selftest.
Capability commands: register, unregister, apply, capture.

Exit codes: 0 ok/ready, 1 error, 2 setup/answer needed, 3 verification mismatch/drift.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import urllib.parse
from typing import Any, Sequence

HERE = pathlib.Path(__file__).resolve()
SCRIPTS_DIR = HERE.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from skillkit_bootstrap import SkillkitUnavailable, load_skillkit  # noqa: E402

REQUIRED_SKILLKIT_API = 1
try:
    _SKILLKIT = load_skillkit(HERE, sys.argv[1:], required_api=REQUIRED_SKILLKIT_API, required_modules=("audit",))
except SkillkitUnavailable as exc:
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if _reconfigure is not None:
            try:
                _reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if "--json" in sys.argv[1:]:
        print(json.dumps(exc.payload, ensure_ascii=True, indent=2))
    else:
        print(f"ASK: {exc.payload.get('ask', 'shared openbot_skillkit is unavailable')}")
    raise SystemExit(2)

from openbot_skillkit import (  # noqa: E402
    audit,
    config as skill_config,
    console,
    files,
    gates,
    git_ops,
    net,
    paths,
    security,
    setup as setup_mod,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations import (  # noqa: E402
    openbot as openbot_api,
    openbot_settings,
)

import fleet_ops as ops  # noqa: E402

_OP_ERRORS = (
    ops.FleetError,
    openbot_api.OpenBotError,
    openbot_settings.SettingsError,
    git_ops.GitError,
)


def _exit_code(exc: Exception) -> int:
    if isinstance(exc, ops.FleetError):
        return exc.exit_code
    return console.EXIT_ERROR


SLUG = "fleet-sync"
VERSION = "2.4.0"
SUMMARY = (
    "Sync OpenBot host registration, layered shared_instructions/AGENTS.md directives, "
    "OS-agnostic OpenBot host settings, skill-injected directives, and agent profile "
    "metadata (name, title, description) with an openbot-fleet repository."
)
DEFAULTS: dict[str, Any] = {
    "fleet_repo_path": "",
    "fleet_repo_url": "",
    "host": "",
    "agents_root": "",
    "openbot_config": "",
    "git_email_domain": "",
}
COMMANDS = {
    "describe": "print this skill signature as JSON",
    "setup": "configure fleet_repo_path, fleet_repo_url, host, agents_root, openbot_config, and optional git_email_domain (supports --dry-run)",
    "status": "read-only summary of fleet registration and live agent drift",
    "gate": "deterministic wake decision for fleet-sync routine (supports --dry-run)",
    "register": "register this existing live host and its agents into openbot-fleet (--force to overwrite; --dry-run)",
    "unregister": "remove hosts/<host>/ from openbot-fleet only without touching live server (dry-run unless --yes)",
    "apply": "unidirectional Fleet -> Server: compose AGENTS.md from directives/ tiers and update profile name/title/description (--dry-run)",
    "sync-skills": "explicit Server -> Fleet: mirror installed skills' directives/ templates into agents/<slug>/directives/50-skills/ (--dry-run, --prune)",
    "capture": "explicit Server -> Fleet: capture live agent directives and profile changes back to fleet (--dry-run)",
    "leave": "cleanly detach this host from fleet (strip fleet directives from live AGENTS.md, remove hosts/<host>/, clean skill data; dry-run unless --yes)",
    "verify": "compare live host, agents, shared_instructions, and settings against openbot-fleet; exit 3 on drift or missing setup",
    "settings-verify": "compare live OpenBot host settings and shared_instructions against openbot-fleet; exit 3 on drift",
    "settings-apply": "apply or stage OS-agnostic OpenBot settings and shared_instructions (--mode preseed|stage|when-stopped; --dry-run)",
    "settings-apply-staged": "validate and atomically apply staged settings with backup and quarantine (--dry-run)",
    "settings-capture": "explicit Server -> Fleet: capture live host settings into hosts/<host>/settings.json (strips host-local IDs; --dry-run)",
    "settings-rollback": "restore backed-up OpenBot settings files atomically (--backup ID|latest; --dry-run)",
    "uninstall": "list then remove only this skill's managed data folder (--dry-run | --yes)",
    "selftest": "run offline unit and end-to-end tests",
}


def _validate_setting(key: str, value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    cleaned = value.strip()
    if key == "host" and not ops.HOST_SLUG_RE.match(cleaned):
        return "host slug must be 2..31 lowercase letters, digits, or hyphens"
    if key == "git_email_domain" and cleaned:
        domain = cleaned.lstrip("@").lower()
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*", domain):
            return "must be a clean DNS domain (e.g. example.test)"
        return None
    if key == "fleet_repo_url" and cleaned:
        if any(ch.isspace() for ch in cleaned) or cleaned.startswith("-"):
            return "must be a clean repository URL"
        if any(ch in cleaned for ch in ("\n", "\r", ";", "&", "|", "`", "$")):
            return "must not contain unsafe shell characters"
        if cleaned.startswith("git@"):
            if not re.fullmatch(r"git@[A-Za-z0-9._-]+:[A-Za-z0-9._/@-]+", cleaned):
                return "must be a clean git URL"
            return None
        try:
            parsed = urllib.parse.urlsplit(cleaned)
        except ValueError:
            return "must be a valid repository URL"
        if parsed.scheme.lower() not in ("https", "http", "ssh", "git") or not parsed.netloc:
            return "unsupported repository URL scheme"
        if parsed.username is not None or parsed.password is not None:
            return "must not contain embedded credentials"
    return None


def _has_symlink_in_tree(folder: pathlib.Path) -> pathlib.Path | None:
    if folder.is_symlink():
        return folder
    if not folder.is_dir():
        return None
    for root, dirs, files_list in os.walk(folder, followlinks=False):
        root_path = pathlib.Path(root)
        for name in (*dirs, *files_list):
            candidate = root_path / name
            if candidate.is_symlink():
                return candidate
    return None


def _load_cfg(shared_root: str | None) -> tuple[dict[str, Any], int | None]:
    try:
        cfg = skill_config.load(SLUG, defaults=DEFAULTS, shared_root=shared_root)
        return cfg, None
    except skill_config.ConfigMissing as exc:
        return {"error": str(exc)}, console.EXIT_NEEDS_INPUT
    except paths.PathError as exc:
        return {"error": str(exc)}, console.EXIT_NEEDS_INPUT


def _resolve_context(
    cfg: dict[str, Any], shared_root: str | None
) -> tuple[pathlib.Path, str, pathlib.Path, pathlib.Path]:
    host = str(cfg.get("host") or "").strip()
    if not ops.HOST_SLUG_RE.match(host):
        raise ops.FleetError("host is missing or invalid in config; run setup", console.EXIT_NEEDS_INPUT)
    raw_repo = str(cfg.get("fleet_repo_path") or "").strip()
    if not raw_repo:
        raise ops.FleetError("fleet_repo_path is missing in config; run setup", console.EXIT_NEEDS_INPUT)
    repo_dir = ops.resolve_fleet_repo(raw_repo, script_path=HERE)
    if not ops.is_valid_fleet_repo(repo_dir):
        raise ops.FleetError(
            f"fleet repository at {repo_dir} is invalid or missing hosts/",
            console.EXIT_NEEDS_INPUT,
        )
    agents_root = pathlib.Path(str(cfg.get("agents_root") or paths.probe_agents_root(shared_root))).expanduser()
    openbot_config = pathlib.Path(
        str(cfg.get("openbot_config") or paths.probe_openbot_config())
    ).expanduser()
    return repo_dir, host, agents_root, openbot_config


def _matches_agent_filter(
    target_agent: str, slug: str, host: str, profile: dict[str, Any]
) -> bool:
    aid = str(profile.get("agent_id") or "")
    return target_agent in (slug, f"{slug}@{host}", aid, str(profile.get("name") or ""))


def _staged_settings_dir(shared_root: str | None) -> pathlib.Path:
    return paths.skill_root(SLUG, shared_root) / "staged-settings"


def _compute_settings_state(
    repo_dir: pathlib.Path,
    host: str,
    openbot_config: pathlib.Path,
    *,
    force_include_shared: bool = False,
) -> dict[str, Any]:
    host_dir = repo_dir / "hosts" / host
    has_settings_source = (
        (repo_dir / "settings" / "defaults.json").is_file()
        or (repo_dir / "settings" / "about-user.md").is_file()
        or (host_dir / "settings.json").is_file()
        or (host_dir / "about-user.md").is_file()
    )
    shared_path = openbot_config / openbot_settings.SHARED_INSTRUCTIONS_FILE
    effective = openbot_settings.load_effective_settings(repo_dir, host)
    shared_payload, shared_meta = openbot_settings.compose_shared_instructions(repo_dir, host)
    expected_sha = str(shared_meta["sha256"])
    shared_applied = openbot_settings.is_shared_instructions_applied(openbot_config, expected_sha)
    live_files = openbot_settings.read_live_settings_files(openbot_config) if openbot_config.exists() else {}
    include_shared = force_include_shared or has_settings_source or shared_path.exists()
    target_files = openbot_settings.render_target_files(
        effective,
        shared_payload if include_shared else None,
        live_files,
    )
    changes = openbot_settings.diff_settings_files(target_files, live_files)
    security_sensitive = sorted(
        {
            field
            for item in changes
            for field in (item.get("sensitive_fields") or [])
        }
    )
    return {
        "enabled": bool(has_settings_source or shared_path.exists()),
        "effective_settings": effective,
        "shared_payload": shared_payload,
        "shared_meta": shared_meta,
        "shared_applied": shared_applied,
        "live_files": live_files,
        "target_files": target_files,
        "changes": changes,
        "drift_count": len(changes),
        "security_sensitive": security_sensitive,
    }


def _compute_drift(
    repo_dir: pathlib.Path,
    host: str,
    agents_root: pathlib.Path,
    openbot_config: pathlib.Path,
    *,
    target_agent: str | None = None,
) -> dict[str, Any]:
    host_doc, fleet_agents = ops.load_fleet_host(repo_dir, host)
    live_agents, conn, warnings = openbot_api.load_live_agents(
        agents_root=agents_root, openbot_config=openbot_config
    )
    fleet_text, host_directives = ops.read_fleet_directives(repo_dir, host)
    if host_doc is None:
        return {
            "registered": False,
            "host": host,
            "fleet_agents": 0,
            "live_agents": len(live_agents),
            "conn": conn,
            "warnings": warnings,
            "items": [],
            "drift_count": 0,
            "settings_state": None,
            "live_list": live_agents,
        }

    settings_state = _compute_settings_state(repo_dir, host, openbot_config)
    shrink_agents_md = bool(settings_state["shared_applied"])

    items: list[dict[str, Any]] = []
    drift_count = 0
    matched_live_ids: set[str] = set()
    matched_fleet_count = 0

    for entry in fleet_agents:
        slug = entry["slug"]
        profile = entry["profile"]
        if target_agent and not _matches_agent_filter(target_agent, slug, host, profile):
            continue
        matched_fleet_count += 1
        live = ops.match_live_agent(profile, slug, live_agents)
        mode = str(profile.get("agents_md_mode") or "composed")
        if shrink_agents_md:
            expected_agents_md = ops.compose_agents_md("", "", entry["agent_text"], mode=mode)
        else:
            expected_agents_md = ops.compose_agents_md(
                fleet_text, host_directives, entry["agent_text"], mode=mode
            )
        if live is None:
            drift_count += 1
            items.append(
                {
                    "id": f"{slug}@{host}",
                    "slug": slug,
                    "status": "missing_on_host",
                    "changes": ["agent missing on live host"],
                }
            )
            continue
        matched_live_ids.add(live["id"])
        changes: list[str] = []
        live_md = live.get("instructions_text")
        if live_md is None or ops.normalize_text(live_md) != ops.normalize_text(expected_agents_md):
            changes.append("AGENTS.md")
        if live.get("db_present"):
            if str(live.get("name") or "").strip() != str(profile.get("name") or "").strip():
                changes.append("name")
            if str(live.get("title") or "").strip() != str(profile.get("title") or "").strip():
                changes.append("title")
            if str(live.get("description") or "").strip() != str(profile.get("description") or "").strip():
                changes.append("description")
        else:
            warnings.append(
                f"{slug}@{host}: missing from openbot.db; skipped name/title/description comparison"
            )
        if changes:
            drift_count += 1
        items.append(
            {
                "id": f"{slug}@{host}",
                "slug": slug,
                "agent_id": live["id"],
                "name": live["name"],
                "status": "drift" if changes else "in_sync",
                "changes": changes,
                "api_accessible": live["api_accessible"],
                "expected_agents_md": expected_agents_md,
                "live": live,
                "profile": profile,
                "agent_text": entry["agent_text"],
            }
        )

    if target_agent and matched_fleet_count == 0:
        raise ops.FleetError(f"no registered agent matches {target_agent!r} on host {host}")

    untracked = [
        {"agent_id": a["id"], "name": a["name"]}
        for a in live_agents
        if a["id"] not in matched_live_ids and not target_agent
    ]
    return {
        "registered": True,
        "host": host,
        "host_doc": host_doc,
        "fleet_agents": len(fleet_agents),
        "live_agents": len(live_agents),
        "conn": conn,
        "warnings": warnings,
        "items": items,
        "untracked_live_agents": untracked,
        "drift_count": drift_count,
        "settings_state": settings_state,
        "live_list": live_agents,
    }


def _unified_diff(old_text: str, new_text: str, label: str) -> list[str]:
    old_lines = old_text.replace("\r\n", "\n").splitlines()
    new_lines = new_text.replace("\r\n", "\n").splitlines()
    raw = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"live/{label}",
            tofile=f"fleet/{label}",
            lineterm="",
            n=2,
        )
    )
    return security.redact_lines(raw)


def _format_apply_lines(
    label: str,
    host: str,
    results: list[dict[str, Any]],
    changed_count: int,
    errors: int,
    warnings: list[str],
) -> str:
    lines = [
        f"{label}: {host} processed {len(results)} agent(s), {changed_count} changed, {errors} error(s)"
    ]
    for res in results:
        action = res["action"]
        changes = res.get("changes") or []
        change_text = f" [{', '.join(changes)}]" if changes else ""
        lines.append(f"  - {res['id']}: {action}{change_text}")
        detail = res.get("detail") or {}
        if "name" in detail:
            n = detail["name"]
            lines.append(
                f"      name: {security.redact_line(str(n['old']))!r} -> {security.redact_line(str(n['new']))!r}"
            )
        if "title" in detail:
            t = detail["title"]
            lines.append(
                f"      title: {security.redact_line(str(t['old']))!r} -> {security.redact_line(str(t['new']))!r}"
            )
        if "description" in detail:
            d = detail["description"]
            lines.append(f"      description: {d['old_len']} chars -> {d['new_len']} chars")
        if "agents_md_diff" in detail:
            diff_lines = detail["agents_md_diff"]
            preview = diff_lines[:30]
            for dline in preview:
                lines.append(f"      {dline}")
            if len(diff_lines) > 30:
                lines.append(f"      ... ({len(diff_lines) - 30} more diff lines)")
    for warn in warnings:
        lines.append(f"  warn: {warn}")
    return "\n".join(lines)


def _strip_internal(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for item in items:
        cleaned.append(
            {
                k: v
                for k, v in item.items()
                if k not in ("expected_agents_md", "live", "profile", "agent_text")
            }
        )
    return cleaned


def _write_instruction_file_preserving_mode(path: pathlib.Path, content: str) -> None:
    existing_mode: int | None = None
    if path.exists():
        existing_mode = stat.S_IMODE(path.stat().st_mode)
    files.atomic_write_text(path, content, private=False)
    if existing_mode is not None:
        files.guarded_chmod(path, existing_mode)


def _write_live_instructions(
    live: dict[str, Any],
    conn: tuple[str, str] | None,
    text: str,
) -> str:
    if live.get("api_accessible") and conn is not None:
        written_name = openbot_api.api_set_instructions(
            conn, str(live["id"]), text, expected=live.get("instructions_text")
        )
        return f"{written_name}(api)"
    ws = pathlib.Path(live["workspace"])
    if not ws.is_dir():
        raise ops.FleetError(f"workspace {ws} missing and Local scripts off")
    target_file = openbot_api.resolve_instruction_file(ws)
    _write_instruction_file_preserving_mode(target_file, text)
    return f"{target_file.name}(file)"


def _commit_host_changes(
    repo_dir: pathlib.Path,
    host: str,
    message: str,
    *,
    cfg: dict[str, Any],
    git_name: str = "",
    git_email: str = "",
    trailers: Sequence[str] = (),
    live_agents: list[dict[str, Any]] | None = None,
    agents_root: pathlib.Path | None = None,
    openbot_config: pathlib.Path | None = None,
) -> str:
    resolved_live = live_agents
    if resolved_live is None and not (git_name.strip() and git_email.strip()):
        if agents_root is not None and openbot_config is not None:
            try:
                resolved_live, _, _ = openbot_api.load_live_agents(
                    agents_root=agents_root,
                    openbot_config=openbot_config,
                )
            except _OP_ERRORS:
                resolved_live = []
        else:
            resolved_live = []
    name, email = ops.resolve_commit_identity(
        host=host,
        live_agents=resolved_live or [],
        git_name=git_name,
        git_email=git_email,
        git_email_domain=str(cfg.get("git_email_domain") or ""),
    )
    return git_ops.git_commit_paths(
        repo_dir,
        [f"hosts/{host}"],
        message,
        git_name=name,
        git_email=email,
        trailers=trailers,
    )


def _remove_fleet_host_dir(
    repo_dir: pathlib.Path,
    host: str,
    *,
    dry_run: bool,
    commit: bool,
    cfg: dict[str, Any],
    git_name: str,
    git_email: str,
    trailers: Sequence[str] = (),
    agents_root: pathlib.Path | None = None,
    openbot_config: pathlib.Path | None = None,
    commit_message: str,
) -> tuple[bool, bool, str | None]:
    hosts_root = repo_dir / "hosts"
    if hosts_root.is_symlink():
        raise ops.FleetError("hosts/ must not be a symlink")
    host_dir = hosts_root / host
    if not files.is_within(host_dir, hosts_root):
        raise ops.FleetError(f"host directory escapes hosts/: {host_dir}")
    existed = host_dir.exists() or host_dir.is_symlink()
    if not existed or dry_run:
        return existed, False, None
    sym = _has_symlink_in_tree(host_dir)
    if sym is not None:
        raise ops.FleetError(f"{sym} is a symlink; refusing to delete")
    files.remove_tree(host_dir)
    ops.run_fleet_check(repo_dir)
    commit_result = None
    if commit:
        commit_result = _commit_host_changes(
            repo_dir,
            host,
            commit_message,
            cfg=cfg,
            git_name=git_name,
            git_email=git_email,
            trailers=trailers,
            agents_root=agents_root,
            openbot_config=openbot_config,
        )
    return True, True, commit_result


def cmd_describe(args: argparse.Namespace) -> int:
    payload = {
        "name": SLUG,
        "version": VERSION,
        "summary": SUMMARY,
        "kind": "capability",
        "requires_config": True,
        "commands": COMMANDS,
        "config_keys": list(DEFAULTS),
        "exit_codes": {"0": "ok", "1": "error", "2": "setup_needed", "3": "drift"},
        "skillkit": {
            "source": _SKILLKIT.get("source"),
            "api": _SKILLKIT.get("api"),
            "version": _SKILLKIT.get("version"),
        },
    }
    console.print_json(payload)
    return console.EXIT_OK


def cmd_setup(args: argparse.Namespace) -> int:
    setup_defaults = dict(DEFAULTS)
    if probed_repo := ops.probe_fleet_repo(script_path=HERE):
        setup_defaults["fleet_repo_path"] = probed_repo
    if probed_agents := paths.probe_agents_root(args.shared_root):
        setup_defaults["agents_root"] = probed_agents
    if probed_config := paths.probe_openbot_config():
        setup_defaults["openbot_config"] = probed_config
    effective_cfg_dir = args.openbot_config or setup_defaults.get("openbot_config") or None
    probed_host, host_source = paths.detect_server_name(effective_cfg_dir)
    if probed_host:
        setup_defaults["host"] = probed_host

    provided: dict[str, Any] = {}
    if args.fleet_repo_path:
        provided["fleet_repo_path"] = args.fleet_repo_path
    if args.fleet_repo_url:
        provided["fleet_repo_url"] = args.fleet_repo_url
    if args.host:
        provided["host"] = args.host
    if args.agents_root:
        provided["agents_root"] = args.agents_root
    if args.openbot_config:
        provided["openbot_config"] = args.openbot_config
    if args.git_email_domain:
        provided["git_email_domain"] = args.git_email_domain.strip().lstrip("@").lower()

    raw_existing: dict[str, Any] = {}
    try:
        raw_existing = skill_config.read_raw(SLUG, args.shared_root)
    except (skill_config.ConfigMissing, paths.PathError):
        raw_existing = {}
    if (
        "fleet_repo_url" not in provided
        and not str(raw_existing.get("fleet_repo_url") or "").strip()
    ):
        candidate_raw = str(
            provided.get("fleet_repo_path")
            or raw_existing.get("fleet_repo_path")
            or setup_defaults.get("fleet_repo_path")
            or ""
        ).strip()
        if candidate_raw:
            try:
                candidate_dir = ops.resolve_fleet_repo(candidate_raw, script_path=HERE)
            except ops.FleetError:
                candidate_dir = None
            if candidate_dir is not None and ops.is_valid_fleet_repo(candidate_dir):
                detected_url = git_ops.git_remote_url(candidate_dir)
                if detected_url and _validate_setting("fleet_repo_url", detected_url) is None:
                    provided["fleet_repo_url"] = detected_url

    def readiness(cfg: dict[str, Any]) -> dict[str, Any]:
        try:
            repo_dir = ops.resolve_fleet_repo(str(cfg["fleet_repo_path"]), script_path=HERE)
        except ops.FleetError as exc:
            return {"ready": False, "status": "fleet_repo_invalid", "ask": str(exc)}
        if not ops.is_valid_fleet_repo(repo_dir):
            return {
                "ready": False,
                "status": "fleet_repo_invalid",
                "ask": (
                    f"fleet repository at {repo_dir} is invalid or missing hosts/. "
                    "Clone openbot-fleet directly into developer/openbot-fleet inside your workspace "
                    "or pass --fleet-repo-path <path>"
                ),
            }
        openbot_cfg_dir = pathlib.Path(str(cfg["openbot_config"])).expanduser()
        db_file = openbot_cfg_dir / "openbot.db"
        if db_file.is_symlink():
            return {
                "ready": False,
                "status": "openbot_db_invalid",
                "ask": f"openbot.db must not be a symlink: {db_file}",
            }
        if not db_file.is_file() and not args.allow_partial_local_scripts:
            return {
                "ready": False,
                "status": "openbot_db_needed",
                "ask": (
                    f"openbot.db not found under openbot_config ({openbot_cfg_dir}). "
                    "Pass --openbot-config <userData path> pointing at the host's OpenBot data directory "
                    "(or --allow-partial-local-scripts to continue without openbot.db)."
                ),
            }
        ls_check = openbot_api.check_local_scripts_readiness(openbot_cfg_dir)
        if not ls_check["listener_active"] or not ls_check["reachable"]:
            if not args.allow_partial_local_scripts:
                return {
                    "ready": False,
                    "status": "local_scripts_needed",
                    "details": {"local_scripts": ls_check},
                    "ask": (
                        f"OpenBot Local scripts API is not reachable ({ls_check['error']}). "
                        "Ensure OpenBot is running and enable 'Local scripts' in agent settings "
                        "(or pass --allow-partial-local-scripts for AGENTS.md-only setup)."
                    ),
                }
            return {
                "ready": True,
                "status": "configured",
                "details": {
                    "fleet_repo": str(repo_dir),
                    "host": cfg["host"],
                    "host_source": "explicit" if args.host else (host_source or "config"),
                    "local_scripts": ls_check,
                },
                "line": f"configured {SLUG} (partial): host={cfg['host']} local_scripts=off",
            }
        missing = ls_check["missing_agents"]
        if missing and not args.allow_partial_local_scripts:
            names = ", ".join(item["name"] for item in missing)
            return {
                "ready": False,
                "status": "local_scripts_missing_on_agents",
                "details": {"local_scripts": ls_check},
                "ask": (
                    f"Local scripts is disabled on agent(s): {names}. "
                    "Enable 'Local scripts' in each agent's OpenBot settings so fleet-sync can "
                    "update profile title/description, then re-run setup (or pass "
                    "--allow-partial-local-scripts to continue with AGENTS.md-only sync for them)."
                ),
            }
        try:
            host_doc, fleet_agents = ops.load_fleet_host(repo_dir, str(cfg["host"]))
        except _OP_ERRORS as exc:
            return {"ready": False, "status": "fleet_repo_invalid", "ask": str(exc)}
        return {
            "ready": True,
            "status": "configured",
            "details": {
                "fleet_repo": str(repo_dir),
                "host": cfg["host"],
                "host_source": "explicit" if args.host else (host_source or "config"),
                "registered": host_doc is not None,
                "fleet_agents": len(fleet_agents),
                "local_scripts": ls_check,
            },
            "line": (
                f"configured {SLUG}: host={cfg['host']} repo={repo_dir} "
                f"registered={host_doc is not None} local_scripts_agents={len(ls_check['api_agent_ids'])}"
            ),
        }

    return setup_mod.run_setup(
        SLUG,
        defaults=setup_defaults,
        provided=provided,
        required=("fleet_repo_path", "host", "agents_root", "openbot_config"),
        prompts={
            "fleet_repo_path": (
                "where is the local openbot-fleet clone? Clone directly into "
                "developer/openbot-fleet inside your workspace or pass --fleet-repo-path <path>"
            ),
            "host": "what host slug identifies this server? Pass --host <slug>",
            "agents_root": "where is this host's OpenBot Agents folder? Pass --agents-root <path>",
            "openbot_config": "where is this host's OpenBot userData folder? Pass --openbot-config <path>",
        },
        shared_root=args.shared_root,
        as_json=args.json,
        validate=_validate_setting,
        readiness=readiness,
        routine_patterns=("fleet-sync-*",),
        dry_run=bool(getattr(args, "dry_run", False)),
    )


def cmd_status(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        repo_dir, host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        report = _compute_drift(repo_dir, host, agents_root, openbot_config)
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "status": "error", "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    payload = {
        "ok": True,
        "host": host,
        "fleet_repo": str(repo_dir),
        "registered": report["registered"],
        "fleet_agents": report["fleet_agents"],
        "live_agents": report["live_agents"],
        "drift_count": report["drift_count"],
        "untracked_live_agents": report.get("untracked_live_agents", []),
        "items": _strip_internal(report["items"]),
        "warnings": report["warnings"],
    }
    lines = [
        f"host={host} registered={report['registered']} "
        f"fleet_agents={report['fleet_agents']} live_agents={report['live_agents']} "
        f"drift={report['drift_count']}"
    ]
    for item in report["items"]:
        ch = f" [{', '.join(item['changes'])}]" if item["changes"] else ""
        lines.append(f"  - {item['id']}: {item['status']}{ch}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(
            args.json,
            {"ok": False, "status": "not_verified", "error": msg},
            f"MISMATCH: {msg}",
        )
        return console.EXIT_DIFF
    try:
        repo_dir, host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        report = _compute_drift(repo_dir, host, agents_root, openbot_config)
    except _OP_ERRORS as exc:
        console.emit(
            args.json,
            {"ok": False, "status": "not_verified", "error": str(exc)},
            f"MISMATCH: {exc}",
        )
        return console.EXIT_DIFF

    settings_state = report.get("settings_state")
    settings_drift = int(settings_state["drift_count"]) if settings_state else 0
    settings_summary = (
        {
            "enabled": bool(settings_state["enabled"]),
            "drift_count": settings_drift,
            "shared_instructions_applied": bool(settings_state["shared_applied"]),
            "changed_files": [c["filename"] for c in settings_state["changes"]],
            "security_sensitive": settings_state["security_sensitive"],
        }
        if settings_state
        else None
    )
    clean = bool(report["registered"]) and report["drift_count"] == 0 and settings_drift == 0
    payload = {
        "ok": clean,
        "status": "verified" if clean else "not_verified",
        "host": host,
        "registered": report["registered"],
        "drift_count": report["drift_count"],
        "settings": settings_summary,
        "items": _strip_internal(report["items"]),
        "untracked_live_agents": report.get("untracked_live_agents", []),
        "warnings": report["warnings"],
    }
    if not report["registered"]:
        console.emit(args.json, payload, f"MISMATCH: host {host} is not registered in openbot-fleet")
        return console.EXIT_DIFF
    if report["drift_count"] > 0 or settings_drift > 0:
        lines: list[str] = []
        if report["drift_count"] > 0:
            lines.append(f"MISMATCH: {report['drift_count']} agent(s) drifted on host {host}")
            for item in report["items"]:
                if item["changes"]:
                    lines.append(f"  - {item['id']}: {', '.join(item['changes'])}")
        if settings_drift > 0 and settings_state is not None:
            lines.append(
                f"MISMATCH: {settings_drift} settings file(s) drifted on host {host} "
                f"(restart required after stage)"
            )
            for item in settings_state["changes"]:
                lines.append(f"  - {item['filename']} ({item['action']})")
        console.emit(args.json, payload, "\n".join(lines))
        return console.EXIT_DIFF
    console.emit(args.json, payload, f"verified: {host} ({report['fleet_agents']} agent(s) in sync)")
    return console.EXIT_OK


def cmd_gate(args: argparse.Namespace) -> int:
    try:
        paths.shared_root(args.shared_root)
    except paths.PathError:
        console.print_json({"wakeAgent": True, "reason": "shared_root_needed"})
        return console.EXIT_OK
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        decision, _ = gates.run_gate(
            SLUG,
            "sync",
            fingerprint_value="unconfigured",
            blockers=["setup_needed"],
            force=args.force,
            read_only=args.dry_run,
            shared_root=args.shared_root,
        )
        return console.EXIT_OK if decision is not None else console.EXIT_ERROR
    try:
        repo_dir, host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        report = _compute_drift(repo_dir, host, agents_root, openbot_config)
    except _OP_ERRORS as exc:
        gates.run_gate(
            SLUG,
            "sync",
            fingerprint_value="error",
            blockers=[str(exc)],
            force=args.force,
            read_only=args.dry_run,
            shared_root=args.shared_root,
        )
        return console.EXIT_OK

    blockers: list[str] = []
    if not report["registered"]:
        blockers.append("host_unregistered")
    elif report["drift_count"] > 0:
        blockers.append(f"drift:{report['drift_count']}")

    fp_data = {
        "host": host,
        "registered": report["registered"],
        "items": [
            {"id": i["id"], "status": i["status"], "changes": i["changes"]} for i in report["items"]
        ],
    }
    settings_state = report.get("settings_state")
    settings_drift = int(settings_state["drift_count"]) if settings_state else 0
    gates.run_gate(
        SLUG,
        "sync",
        fingerprint_value=gates.fingerprint(fp_data),
        blockers=blockers,
        force=args.force,
        read_only=args.dry_run,
        shared_root=args.shared_root,
        detail={
            "host": host,
            "drift_count": report["drift_count"],
            "settings_drift_count": settings_drift,
        },
    )
    return console.EXIT_OK


def cmd_register(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        repo_dir, cfg_host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        host = ops.require_host_slug((args.host or cfg_host).strip())
        if args.pull and not args.dry_run:
            git_ops.git_pull_ff(repo_dir)
        existing_host_doc, existing_agents = ops.load_fleet_host(repo_dir, host)
        if existing_host_doc is not None and not args.force:
            raise ops.FleetError(
                f"host {host} is already registered in {repo_dir}; pass --force to update"
            )
        live_agents, _, warnings = openbot_api.load_live_agents(
            agents_root=agents_root, openbot_config=openbot_config
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    db_live = [agent for agent in live_agents if agent.get("db_present")]
    for agent in live_agents:
        if not agent.get("db_present"):
            warnings.append(f"{agent['id']}: missing from openbot.db, skipped during register")
    slug_map = ops.assign_unique_slugs(db_live, existing_agents)
    host_doc: dict[str, Any] = {
        "schema": 1,
        "host": host,
        "os": args.os or paths.default_os_name(),
        "runtime": args.runtime or paths.detect_runtime(),
        "agents_root": str(agents_root),
        "openbot_config": str(openbot_config),
    }
    dokploy_app = (
        args.dokploy_app
        or (str(existing_host_doc.get("dokploy_app") or "").strip() if existing_host_doc else "")
    )
    if dokploy_app:
        if security.secret_matches(dokploy_app):
            msg = "refusing to register secret-like content in dokploy_app"
            console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
            return console.EXIT_ERROR
        host_doc["dokploy_app"] = dokploy_app

    try:
        fleet_text, host_dir_text = ops.read_fleet_directives(repo_dir, host)
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    existing_by_slug = {entry["slug"]: entry for entry in existing_agents}
    hosts_root = repo_dir / "hosts"
    host_dir = hosts_root / host

    planned_agents: list[dict[str, Any]] = []
    secret_findings: list[str] = []
    limit_errors: list[str] = []
    for agent in db_live:
        desc = str(agent["description"] or "").strip()
        if not desc:
            warnings.append(f"{agent['name']} ({agent['id']}): empty description; using placeholder for schema validity")
            desc = f"Agent {agent['name']} on {host}."
        if len(desc) > openbot_api.MAX_DESCRIPTION_CHARS:
            warnings.append(
                f"{agent['name']} ({agent['id']}): description exceeds {openbot_api.MAX_DESCRIPTION_CHARS} chars; truncated"
            )
            desc = desc[: openbot_api.MAX_DESCRIPTION_CHARS]
        name = str(agent["name"]).strip()[: openbot_api.MAX_NAME_CHARS] or str(agent["id"])[: openbot_api.MAX_NAME_CHARS]
        title = str(agent["title"] or "").strip()[: openbot_api.MAX_TITLE_CHARS]

        slug = slug_map[agent["id"]]
        raw_md = agent.get("instructions_text") or ""
        mode = "composed"
        existing_entry = existing_by_slug.get(slug)
        if existing_entry and len(existing_entry["directive_files"]) > 1:
            agent_text = existing_entry["agent_text"]
            write_directives = False
            directive_target: pathlib.Path | None = None
            warnings.append(
                f"{slug}@{host}: existing modular directives/ kept ({len(existing_entry['directive_files'])} files)"
            )
        else:
            agent_text = ops.initial_role_markdown(raw_md, name)
            write_directives = True
            if existing_entry and existing_entry["directive_files"]:
                directive_target = existing_entry["directive_files"][0]
            else:
                directive_target = host_dir / "agents" / slug / "directives" / "00-role.md"

        if any(security.secret_matches(val) for val in (agent_text, desc, name, title)):
            secret_findings.append(f"{slug}@{host}")

        rendered_len = len(ops.compose_agents_md(fleet_text, host_dir_text, agent_text, mode=mode))
        if rendered_len > openbot_api.MAX_AGENTS_MD_CHARS:
            limit_errors.append(
                f"{slug}@{host} ({rendered_len} > {openbot_api.MAX_AGENTS_MD_CHARS} chars)"
            )

        profile_doc: dict[str, Any] = {
            "schema": 1,
            "slug": slug,
            "agent_id": agent["id"],
            "name": name,
            "title": title,
            "description": desc,
            "agents_md_mode": mode,
        }
        if isinstance(agent.get("runtime"), dict):
            profile_doc["runtime"] = agent["runtime"]
        planned_agents.append(
            {
                "id": f"{slug}@{host}",
                "slug": slug,
                "agent_id": agent["id"],
                "agents_md_mode": mode,
                "profile": profile_doc,
                "agent_text": agent_text,
                "write_directives": write_directives,
                "directive_target": directive_target,
            }
        )

    if secret_findings:
        msg = "refusing to register secret-like content for: " + ", ".join(secret_findings)
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR
    if limit_errors:
        msg = "rendered AGENTS.md exceeds OpenBot limit for: " + ", ".join(limit_errors)
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR

    planned_slugs = {item["slug"] for item in planned_agents}
    stale_slugs = sorted(entry["slug"] for entry in existing_agents if entry["slug"] not in planned_slugs)
    if args.prune and not planned_agents and existing_agents:
        msg = (
            f"refusing --prune for {host}: 0 agents found in openbot.db while "
            f"{len(existing_agents)} exist in openbot-fleet (check --openbot-config)"
        )
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR
    if stale_slugs and not args.prune:
        warnings.append(
            "stale fleet agent folders kept (pass --prune to remove): " + ", ".join(stale_slugs)
        )

    if hosts_root.is_symlink() or host_dir.is_symlink() or (host_dir / "agents").is_symlink():
        msg = "fleet hosts/ or host agents/ directory must not be a symlink"
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR
    if not args.dry_run:
        for item in planned_agents:
            agent_dir = host_dir / "agents" / item["slug"]
            if agent_dir.is_symlink():
                msg = f"{agent_dir} must not be a symlink"
                console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
                return console.EXIT_ERROR
        if args.prune:
            for stale in stale_slugs:
                stale_dir = host_dir / "agents" / stale
                sym = _has_symlink_in_tree(stale_dir)
                if sym is not None:
                    msg = f"refusing to prune symlinked path: {sym}"
                    console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
                    return console.EXIT_ERROR
        files.atomic_write_json(host_dir / "host.json", host_doc, private=False)
        host_directives_dir = host_dir / "directives"
        if not host_directives_dir.exists():
            files.atomic_write_text(host_directives_dir / ".gitkeep", "\n", private=False)
        for item in planned_agents:
            agent_dir = host_dir / "agents" / item["slug"]
            files.atomic_write_json(agent_dir / "profile.json", item["profile"], private=False)
            if item["write_directives"] and item["directive_target"] is not None:
                target_file = item["directive_target"]
                existing_raw = target_file.read_text(encoding="utf-8") if target_file.is_file() else None
                files.atomic_write_text(
                    target_file,
                    ops.with_frontmatter(item["agent_text"], existing_raw),
                    private=False,
                )
        if args.prune:
            for stale in stale_slugs:
                stale_dir = host_dir / "agents" / stale
                if stale_dir.is_dir() and files.is_within(stale_dir, host_dir / "agents"):
                    files.remove_tree(stale_dir)
        try:
            ops.run_fleet_check(repo_dir)
        except _OP_ERRORS as exc:
            console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
            return _exit_code(exc)

    commit_result = None
    if args.commit and not args.dry_run:
        try:
            commit_result = _commit_host_changes(
                repo_dir,
                host,
                f"fleet: register {host}",
                cfg=cfg,
                git_name=args.git_name,
                git_email=args.git_email,
                trailers=args.trailer,
                live_agents=live_agents,
            )
        except _OP_ERRORS as exc:
            console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
            return _exit_code(exc)

    next_step = "run: python3 scripts/skill.py apply (to push composed AGENTS.md to live agents)"
    payload = {
        "ok": True,
        "dry_run": bool(args.dry_run),
        "host": host,
        "host_dir": str(host_dir),
        "agents": [
            {"id": i["id"], "agent_id": i["agent_id"], "agents_md_mode": i["agents_md_mode"]}
            for i in planned_agents
        ],
        "pruned": stale_slugs if args.prune else [],
        "commit": commit_result,
        "warnings": warnings,
        "next": next_step,
    }
    prefix = "dry-run register" if args.dry_run else "registered"
    lines = [f"{prefix}: {host} ({len(planned_agents)} agent(s)) -> {host_dir}"]
    for item in planned_agents:
        lines.append(
            f"  - {item['id']} (id={item['agent_id']}, mode={item['agents_md_mode']}, "
            f"title={item['profile']['title']!r})"
        )
    for warn in warnings:
        lines.append(f"  warn: {warn}")
    lines.append(f"next: {next_step}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_OK


def cmd_unregister(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    dry_run = bool(args.dry_run or not args.yes)
    try:
        repo_dir, cfg_host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        host = ops.require_host_slug((args.host or cfg_host).strip())
        host_dir = repo_dir / "hosts" / host
        existed, removed, commit_result = _remove_fleet_host_dir(
            repo_dir,
            host,
            dry_run=dry_run,
            commit=bool(args.commit),
            cfg=cfg,
            git_name=args.git_name,
            git_email=args.git_email,
            trailers=args.trailer,
            agents_root=agents_root,
            openbot_config=openbot_config,
            commit_message=f"fleet: unregister {host}",
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    payload = {
        "ok": True,
        "dry_run": dry_run,
        "host": host,
        "existed": existed,
        "removed": removed,
        "commit": commit_result,
    }
    if not existed:
        console.emit(args.json, payload, f"unregister: {host} was not registered")
        return console.EXIT_OK
    if dry_run:
        console.emit(
            args.json,
            payload,
            f"dry-run unregister: would remove {host_dir} (pass --yes to apply; live server untouched)",
        )
        return console.EXIT_OK
    console.emit(args.json, payload, f"unregistered: {host} (live server untouched)")
    return console.EXIT_OK


def cmd_apply(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        repo_dir, host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        if args.pull and not args.dry_run:
            git_ops.git_pull_ff(repo_dir)
        report = _compute_drift(
            repo_dir, host, agents_root, openbot_config, target_agent=args.agent or None
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    if not report["registered"]:
        msg = f"host {host} is not registered in openbot-fleet; run register first"
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR

    conn = report["conn"]
    warnings = list(report["warnings"])
    results: list[dict[str, Any]] = []
    errors = 0

    for item in report["items"]:
        if item["status"] == "missing_on_host":
            errors += 1
            results.append({"id": item["id"], "action": "missing_on_host", "changes": item["changes"]})
            continue
        changes = list(item["changes"])
        if not changes:
            results.append({"id": item["id"], "action": "no_change", "changes": []})
            continue
        live = item["live"]
        profile = item["profile"]
        detail: dict[str, Any] = {}
        if "name" in changes:
            detail["name"] = {
                "old": str(live.get("name") or "").strip(),
                "new": str(profile.get("name") or "").strip(),
            }
        if "title" in changes:
            detail["title"] = {
                "old": str(live.get("title") or "").strip(),
                "new": str(profile.get("title") or "").strip(),
            }
        if "description" in changes:
            detail["description"] = {
                "old_len": len(str(live.get("description") or "").strip()),
                "new_len": len(str(profile.get("description") or "").strip()),
            }
        if "AGENTS.md" in changes:
            detail["agents_md_diff"] = _unified_diff(
                live.get("instructions_text") or "",
                item["expected_agents_md"],
                f"{item['slug']}/AGENTS.md",
            )
        if args.dry_run:
            results.append(
                {
                    "id": item["id"],
                    "action": "would_apply",
                    "changes": changes,
                    "detail": detail,
                }
            )
            continue

        # Pre-flight validation before any write for this agent
        pre_errors: list[str] = []
        if "AGENTS.md" in changes and len(item["expected_agents_md"]) > openbot_api.MAX_AGENTS_MD_CHARS:
            pre_errors.append(
                f"{item['id']}: rendered AGENTS.md is {len(item['expected_agents_md'])} chars "
                f"(exceeds OpenBot limit {openbot_api.MAX_AGENTS_MD_CHARS})"
            )
        profile_changes = [c for c in ("name", "title", "description") if c in changes]
        if profile_changes:
            if not (item["api_accessible"] and conn is not None):
                pre_errors.append(
                    f"{item['id']}: Local scripts is off; cannot update profile name/title/description via API"
                )
            else:
                try:
                    openbot_api.validate_profile_fields(
                        name=str(profile.get("name") or "").strip() if "name" in changes else None,
                        title=str(profile.get("title") or "").strip() if "title" in changes else None,
                        description=str(profile.get("description") or "").strip() if "description" in changes else None,
                    )
                except openbot_api.OpenBotError as exc:
                    pre_errors.append(f"{item['id']}: {exc}")

        if pre_errors:
            errors += len(pre_errors)
            warnings.extend(pre_errors)
            results.append(
                {
                    "id": item["id"],
                    "action": "failed",
                    "changes": [],
                    "detail": detail,
                }
            )
            continue

        applied: list[str] = []
        item_errors = 0
        if "AGENTS.md" in changes:
            try:
                applied.append(_write_live_instructions(live, conn, item["expected_agents_md"]))
            except (net.NetError, OSError, *_OP_ERRORS) as exc:
                item_errors += 1
                errors += 1
                warnings.append(f"{item['id']}: failed to update instructions ({exc})")

        if profile_changes:
            try:
                openbot_api.api_update_profile(
                    conn,  # type: ignore[arg-type]
                    live["id"],
                    name=str(profile.get("name") or "").strip() if "name" in changes else None,
                    title=str(profile.get("title") or "").strip() if "title" in changes else None,
                    description=str(profile.get("description") or "").strip() if "description" in changes else None,
                )
                applied.extend(profile_changes)
            except (net.NetError, *_OP_ERRORS) as exc:
                item_errors += 1
                errors += 1
                warnings.append(f"{item['id']}: failed to update profile via API ({exc})")

        if item_errors and applied:
            action = "partial"
        elif item_errors:
            action = "failed"
        else:
            action = "applied"
        results.append(
            {
                "id": item["id"],
                "action": action,
                "changes": applied,
                "detail": detail,
            }
        )

    payload = {
        "ok": errors == 0,
        "dry_run": bool(args.dry_run),
        "host": host,
        "results": results,
        "warnings": warnings,
    }
    changed_count = sum(1 for r in results if r["action"] in ("applied", "would_apply", "partial"))
    label = "dry-run apply" if args.dry_run else "apply"
    console.emit(
        args.json,
        payload,
        _format_apply_lines(label, host, results, changed_count, errors, warnings),
    )
    return console.EXIT_OK if errors == 0 else console.EXIT_ERROR


def cmd_sync_skills(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        repo_dir, host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        host_doc, fleet_agents = ops.load_fleet_host(repo_dir, host)
        if host_doc is None:
            raise ops.FleetError(f"host {host} is not registered in openbot-fleet; run register first")
        live_agents, _, warnings = openbot_api.load_live_agents(
            agents_root=agents_root, openbot_config=openbot_config
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    matched_entries = [
        entry
        for entry in fleet_agents
        if not args.agent or _matches_agent_filter(args.agent, entry["slug"], host, entry["profile"])
    ]
    if args.agent and not matched_entries:
        msg = f"no registered agent matches {args.agent!r} on host {host}"
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR

    all_actions: list[dict[str, Any]] = []
    errors = 0
    for entry in matched_entries:
        slug = entry["slug"]
        profile = dict(entry["profile"])
        live = ops.match_live_agent(profile, slug, live_agents)
        if live is None:
            errors += 1
            warnings.append(f"{slug}@{host}: missing on live host, skipped")
            continue
        try:
            agent_actions = ops.plan_skill_directives(
                host=host,
                slug=slug,
                agent_name=str(profile.get("name") or live["name"]),
                agent_id=str(live["id"]),
                workspace=pathlib.Path(str(live["workspace"])),
                agent_directives_dir=entry["directives_dir"],
                prune=bool(args.prune),
            )
        except _OP_ERRORS as exc:
            errors += 1
            warnings.append(str(exc))
            continue
        all_actions.extend(agent_actions)

    mutating_actions = [a for a in all_actions if a["action"] in ("create", "update", "disable", "prune")]
    if not args.dry_run and mutating_actions:
        for item in mutating_actions:
            target: pathlib.Path = item["path"]
            if item["action"] == "prune":
                if target.is_file() and not target.is_symlink():
                    target.unlink()
            else:
                files.atomic_write_text(target, str(item["content"]), private=False)
        try:
            ops.run_fleet_check(repo_dir)
        except _OP_ERRORS as exc:
            console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
            return _exit_code(exc)

    commit_result = None
    if args.commit and not args.dry_run and mutating_actions:
        try:
            commit_result = _commit_host_changes(
                repo_dir,
                host,
                f"fleet: sync skill directives for {args.agent or host}",
                cfg=cfg,
                git_name=args.git_name,
                git_email=args.git_email,
                trailers=args.trailer,
                live_agents=live_agents,
            )
        except _OP_ERRORS as exc:
            console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
            return _exit_code(exc)

    action_label = {
        "create": "would_create" if args.dry_run else "created",
        "update": "would_update" if args.dry_run else "updated",
        "disable": "would_disable" if args.dry_run else "disabled",
        "prune": "would_prune" if args.dry_run else "pruned",
        "locked": "locked",
        "unmanaged": "unmanaged",
        "unchanged": "unchanged",
    }
    public_items = [
        {
            "agent": a["agent"],
            "skill": a["skill"],
            "file": a["file"],
            "action": action_label[a["action"]],
        }
        for a in all_actions
    ]
    next_step = (
        "run: python3 scripts/skill.py apply && python3 scripts/skill.py verify"
        if mutating_actions
        else "no skill directive changes needed"
    )
    payload = {
        "ok": errors == 0,
        "dry_run": bool(args.dry_run),
        "host": host,
        "changed_count": len(mutating_actions),
        "items": public_items,
        "commit": commit_result,
        "warnings": warnings,
        "next": next_step,
    }
    label = "dry-run sync-skills" if args.dry_run else "sync-skills"
    lines = [f"{label}: {host} ({len(public_items)} entry(s), {len(mutating_actions)} changed, {errors} error(s))"]
    if public_items:
        lines.append("| Agent | Skill | File | Action |")
        lines.append("| --- | --- | --- | --- |")
        for item in public_items:
            lines.append(f"| {item['agent']} | {item['skill']} | {item['file']} | {item['action']} |")
    for warn in warnings:
        lines.append(f"  warn: {warn}")
    lines.append(f"next: {next_step}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_OK if errors == 0 else console.EXIT_ERROR


def cmd_capture(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        repo_dir, host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        host_doc, fleet_agents = ops.load_fleet_host(repo_dir, host)
        if host_doc is None:
            raise ops.FleetError(f"host {host} is not registered in openbot-fleet; run register first")
        fleet_text, host_directives = ops.read_fleet_directives(repo_dir, host)
        live_agents, _, warnings = openbot_api.load_live_agents(
            agents_root=agents_root, openbot_config=openbot_config
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    matched_entries = [
        entry
        for entry in fleet_agents
        if not args.agent or _matches_agent_filter(args.agent, entry["slug"], host, entry["profile"])
    ]
    if args.agent and not matched_entries:
        msg = f"no registered agent matches {args.agent!r} on host {host}"
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR

    expected_upper = "\n\n".join(
        part.strip() for part in (fleet_text, host_directives) if part.strip()
    )

    planned: list[dict[str, Any]] = []
    secret_findings: list[str] = []
    errors = 0

    for entry in matched_entries:
        slug = entry["slug"]
        profile = dict(entry["profile"])
        live = ops.match_live_agent(profile, slug, live_agents)
        if live is None:
            errors += 1
            warnings.append(f"{slug}@{host}: missing on live host, skipped")
            continue
        if not live.get("db_present"):
            errors += 1
            warnings.append(f"{slug}@{host}: missing from openbot.db, skipped to avoid wiping profile")
            continue
        raw_md = live.get("instructions_text")
        if raw_md is None:
            errors += 1
            warnings.append(f"{slug}@{host}: live AGENTS.md/CLAUDE.md unreadable or missing, skipped")
            continue

        desc = str(live["description"] or "").strip()
        if not desc:
            errors += 1
            warnings.append(f"{slug}@{host}: live description is empty; skipped")
            continue
        if len(desc) > openbot_api.MAX_DESCRIPTION_CHARS:
            warnings.append(
                f"{slug}@{host}: live description exceeds {openbot_api.MAX_DESCRIPTION_CHARS} chars; truncated"
            )
            desc = desc[: openbot_api.MAX_DESCRIPTION_CHARS]

        existing_mode = str(profile.get("agents_md_mode") or "composed")
        mode, upper, agent_body = ops.split_agents_md(raw_md)
        if existing_mode == "composed" and mode == "standalone" and not args.allow_standalone:
            errors += 1
            warnings.append(
                f"{slug}@{host}: agent directives marker missing in live instructions; "
                "refusing to convert composed agent to standalone (pass --allow-standalone to override)"
            )
            continue

        existing_agent_text = entry["agent_text"]
        if not agent_body and existing_agent_text.strip():
            errors += 1
            warnings.append(f"{slug}@{host}: live agent directives are empty, skipped")
            continue

        agent_out = (agent_body.rstrip() + "\n") if agent_body.strip() else ""
        directives_changed = ops.normalize_text(agent_out) != ops.normalize_text(existing_agent_text)
        directive_files: list[pathlib.Path] = entry["directive_files"]
        if directives_changed and len(directive_files) > 1:
            errors += 1
            warnings.append(
                f"{slug}@{host}: agent directives/ has {len(directive_files)} files; "
                f"edit hosts/{host}/agents/{slug}/directives/ directly"
            )
            continue

        target_directive_file = (
            directive_files[0]
            if directive_files
            else (entry["directives_dir"] / "00-role.md")
        )

        name = str(live["name"]).strip()[: openbot_api.MAX_NAME_CHARS] or str(live["id"])[: openbot_api.MAX_NAME_CHARS]
        title = str(live["title"] or "").strip()[: openbot_api.MAX_TITLE_CHARS]
        new_profile: dict[str, Any] = {
            "schema": 1,
            "slug": slug,
            "agent_id": live["id"],
            "name": name,
            "title": title,
            "description": desc,
            "agents_md_mode": mode,
        }
        runtime_snap = live.get("runtime") if isinstance(live.get("runtime"), dict) else profile.get("runtime")
        if isinstance(runtime_snap, dict):
            new_profile["runtime"] = runtime_snap

        if mode == "composed" and ops.normalize_text(upper) != ops.normalize_text(expected_upper):
            warnings.append(
                f"{slug}@{host}: upper directives differ from fleet/host directives; "
                f"edit directives/ or hosts/{host}/directives/ directly in openbot-fleet"
            )

        if any(security.secret_matches(val) for val in (agent_out, desc, name, title)):
            secret_findings.append(f"{slug}@{host}")

        changes: list[str] = []
        for field in ("name", "title", "description", "agents_md_mode", "runtime"):
            if new_profile.get(field) != profile.get(field):
                changes.append(field)
        if directives_changed:
            changes.append("directives")

        planned.append(
            {
                "id": f"{slug}@{host}",
                "entry": entry,
                "new_profile": new_profile,
                "agent_out": agent_out,
                "directives_changed": directives_changed,
                "target_directive_file": target_directive_file,
                "changes": changes,
                "agents_md_mode": mode,
            }
        )

    if secret_findings:
        msg = "refusing to capture secret-like content in: " + ", ".join(secret_findings)
        console.emit(args.json, {"ok": False, "error": msg}, f"error: {msg}")
        return console.EXIT_ERROR

    captured: list[dict[str, Any]] = []
    for item in planned:
        changes = item["changes"]
        if not args.dry_run and changes:
            files.atomic_write_json(item["entry"]["profile_path"], item["new_profile"], private=False)
            if item["directives_changed"]:
                target_file = item["target_directive_file"]
                existing_raw = target_file.read_text(encoding="utf-8") if target_file.is_file() else None
                files.atomic_write_text(
                    target_file,
                    ops.with_frontmatter(item["agent_out"], existing_raw, default_frontmatter=False),
                    private=False,
                )
        action = (
            "no_change"
            if not changes
            else ("would_capture" if args.dry_run else "captured")
        )
        captured.append(
            {
                "id": item["id"],
                "action": action,
                "changes": changes,
                "agents_md_mode": item["agents_md_mode"],
            }
        )

    any_written = any(item["changes"] for item in captured)
    if not args.dry_run and any_written:
        try:
            ops.run_fleet_check(repo_dir)
        except _OP_ERRORS as exc:
            console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
            return _exit_code(exc)

    commit_result = None
    if args.commit and not args.dry_run and any_written:
        try:
            commit_result = _commit_host_changes(
                repo_dir,
                host,
                f"fleet: capture {args.agent or host}",
                cfg=cfg,
                git_name=args.git_name,
                git_email=args.git_email,
                trailers=args.trailer,
                live_agents=live_agents,
            )
        except _OP_ERRORS as exc:
            console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
            return _exit_code(exc)

    changed_count = sum(1 for item in captured if item["changes"])
    payload = {
        "ok": errors == 0,
        "dry_run": bool(args.dry_run),
        "host": host,
        "captured": captured,
        "changed_count": changed_count,
        "commit": commit_result,
        "warnings": warnings,
    }
    label = "dry-run capture" if args.dry_run else "capture"
    lines = [f"{label}: {host} inspected {len(captured)} agent(s), {changed_count} changed, {errors} error(s)"]
    for item in captured:
        ch = f" [{', '.join(item['changes'])}]" if item["changes"] else ""
        lines.append(f"  - {item['id']}: {item['action']}{ch}")
    for warn in warnings:
        lines.append(f"  warn: {warn}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_OK if errors == 0 else console.EXIT_ERROR


def cmd_leave(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err

    dry_run = bool(args.dry_run or not args.yes)
    try:
        repo_dir, cfg_host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        host = ops.require_host_slug((args.host or cfg_host).strip())
        hosts_root = repo_dir / "hosts"
        if hosts_root.is_symlink():
            raise ops.FleetError("hosts/ must not be a symlink")
        host_dir = hosts_root / host
        if not files.is_within(host_dir, hosts_root):
            raise ops.FleetError(f"host directory escapes hosts/: {host_dir}")
        sym = _has_symlink_in_tree(host_dir)
        if sym is not None:
            raise ops.FleetError(f"{sym} is a symlink; refusing to remove")
        if args.commit and (host_dir.exists() or host_dir.is_symlink()):
            git_ops.check_clean_staged_index(repo_dir, [f"hosts/{host}"])
        uninstall_entry = uninstall_mod.inspect(SLUG, args.shared_root)
        if uninstall_entry["problems"]:
            raise ops.FleetError("; ".join(uninstall_entry["problems"]))
        report = _compute_drift(repo_dir, host, agents_root, openbot_config)
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    conn = report["conn"]
    warnings = list(report["warnings"])
    plan_items: list[dict[str, Any]] = []
    preflight_errors: list[str] = []

    if report["registered"]:
        source_rows = report["items"]
    else:
        source_rows = [
            {
                "id": f"{paths.slugify(live['name']) or live['id']}@{host}",
                "slug": paths.slugify(live["name"]) or live["id"],
                "status": "unregistered_live",
                "live": live,
                "profile": {"agents_md_mode": "standalone"},
                "agent_text": "",
            }
            for live in report["live_list"]
        ]

    for item in source_rows:
        if item.get("status") == "missing_on_host":
            warnings.append(f"{item['id']}: missing on live host; skipped AGENTS.md detach")
            plan_items.append({"id": item["id"], "action": "skipped_missing_on_host", "changed": False})
            continue
        live = item["live"]
        live_text = live.get("instructions_text")
        mode = str((item.get("profile") or {}).get("agents_md_mode") or "composed")
        detached = ops.detach_agents_md(
            live_text,
            str(item.get("agent_text") or ""),
            mode=mode,
            keep_live_directives=bool(args.keep_live_directives),
        )
        needs_write = detached is not None and (
            ops.MANAGED_HEADER in (live_text or "")
            or ops.normalize_text(detached) != ops.normalize_text(live_text or "")
        )
        if not needs_write:
            plan_items.append({"id": item["id"], "action": "no_change", "changed": False})
            continue
        diff = _unified_diff(live_text or "", detached or "", f"{item['slug']}/AGENTS.md")
        writable = bool((live.get("api_accessible") and conn is not None) or pathlib.Path(live["workspace"]).is_dir())
        if not writable:
            preflight_errors.append(
                f"{item['id']}: workspace {live['workspace']} missing and Local scripts off"
            )
        plan_items.append(
            {
                "id": item["id"],
                "action": "would_detach" if dry_run else "detached",
                "changed": True,
                "live": live,
                "target_md": detached,
                "diff": diff,
            }
        )

    if preflight_errors:
        msg = "; ".join(preflight_errors)
        console.emit(args.json, {"ok": False, "error": msg, "warnings": warnings}, f"error: {msg}")
        return console.EXIT_ERROR

    if not dry_run:
        for entry in plan_items:
            if not entry.get("changed"):
                continue
            try:
                written = _write_live_instructions(entry["live"], conn, entry["target_md"])
                entry["written_via"] = written
            except (net.NetError, OSError, *_OP_ERRORS) as exc:
                msg = f"{entry['id']}: failed to update live instructions ({exc}); aborting before deleting fleet records"
                console.emit(args.json, {"ok": False, "error": msg, "warnings": warnings}, f"error: {msg}")
                return console.EXIT_ERROR

    try:
        host_existed, host_removed, commit_result = _remove_fleet_host_dir(
            repo_dir,
            host,
            dry_run=dry_run,
            commit=bool(args.commit),
            cfg=cfg,
            git_name=args.git_name,
            git_email=args.git_email,
            trailers=args.trailer,
            agents_root=agents_root,
            openbot_config=openbot_config,
            commit_message=f"fleet: leave {host}",
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc), "warnings": warnings}, f"error: {exc}")
        return _exit_code(exc)

    shared_clear_payload = {
        openbot_settings.SHARED_INSTRUCTIONS_FILE: {
            "version": 1,
            "enabled": False,
            "aboutUser": "",
            "rules": "",
        }
    }
    shared_clear_action = "absent"
    if (openbot_config / openbot_settings.SHARED_INSTRUCTIONS_FILE).exists() or (
        openbot_config / openbot_settings.APPLIED_MARKER_FILE
    ).exists():
        shared_clear_action = "would_clear" if dry_run else "staged_clear"
        if not dry_run:
            liveness = openbot_settings.detect_openbot_running(openbot_config)
            if liveness["running"]:
                openbot_settings.stage_settings(_staged_settings_dir(args.shared_root), shared_clear_payload)
                warnings.append(
                    "OpenBot is running; staged clearing openbot-server-shared-instructions-v1.json for next restart"
                )
            else:
                openbot_settings.apply_settings_files(openbot_config, shared_clear_payload, backup=True)
                shared_clear_action = "cleared"

    skill_existed = uninstall_entry["status"] != "absent"
    skill_removed = False
    if skill_existed and not dry_run:
        root = paths.config_home(args.shared_root)
        folder = pathlib.Path(uninstall_entry["path"])
        if folder.is_symlink() or not folder.is_dir() or not files.is_within(folder, root / "skills"):
            msg = "skill folder changed before removal; refusing to delete"
            console.emit(args.json, {"ok": False, "error": msg, "warnings": warnings}, f"error: {msg}")
            return console.EXIT_ERROR
        files.remove_tree(folder)
        skill_removed = True

    next_steps: list[str] = []
    if commit_result and commit_result not in ("no change to commit", "no files to commit"):
        next_steps.append(f"Run git -C {repo_dir} push origin main to publish the removal.")
    elif host_existed:
        next_steps.append(f"Commit and push the removal in {repo_dir} when ready.")
    next_steps.append(
        "Remove the installed fleet-sync skill using OpenBot's openbot.uninstall_skill tool "
        "(never delete .agents/skills or .claude/skills folders by hand)."
    )

    clean_agents = [
        {k: v for k, v in item.items() if k not in ("live", "target_md")}
        for item in plan_items
    ]
    payload = {
        "ok": True,
        "dry_run": dry_run,
        "host": host,
        "keep_live_directives": bool(args.keep_live_directives),
        "shared_instructions_cleanup": shared_clear_action,
        "agents": clean_agents,
        "fleet_host": {
            "path": str(host_dir),
            "existed": host_existed,
            "removed": host_removed,
            "commit": commit_result,
        },
        "skill_data": {
            "path": uninstall_entry["path"],
            "existed": skill_existed,
            "removed": skill_removed,
            "file_count": uninstall_entry["file_count"],
        },
        "warnings": warnings,
        "next": next_steps,
    }
    label = "dry-run leave" if dry_run else "left fleet"
    lines = [
        f"{label}: {host} (agents={len(clean_agents)}, host_dir={'remove' if host_existed else 'absent'}, "
        f"skill_data={'remove' if skill_existed else 'absent'})"
    ]
    for item in clean_agents:
        lines.append(f"  - {item['id']}: {item['action']}")
    for step in next_steps:
        lines.append(f"next: {step}")
    for warn in warnings:
        lines.append(f"  warn: {warn}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_OK


def cmd_settings_verify(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_verified", "error": msg}, f"MISMATCH: {msg}")
        return console.EXIT_DIFF
    try:
        repo_dir, host, _, openbot_config = _resolve_context(cfg, args.shared_root)
        if args.pull:
            git_ops.git_pull_ff(repo_dir)
        state = _compute_settings_state(repo_dir, host, openbot_config, force_include_shared=True)
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "status": "not_verified", "error": str(exc)}, f"MISMATCH: {exc}")
        return console.EXIT_DIFF
    clean = state["drift_count"] == 0
    payload = {
        "ok": clean,
        "status": "verified" if clean else "drift",
        "host": host,
        "drift_count": state["drift_count"],
        "shared_instructions_applied": state["shared_applied"],
        "about_user_source": state["shared_meta"]["about_user_source"],
        "about_user_utf16": state["shared_meta"]["about_user_utf16"],
        "rules_utf16": state["shared_meta"]["rules_utf16"],
        "security_sensitive": state["security_sensitive"],
        "changes": state["changes"],
    }
    if clean:
        console.emit(args.json, payload, f"verified settings: {host} (0 file(s) drifted)")
        return console.EXIT_OK
    lines = [f"MISMATCH: {state['drift_count']} settings file(s) drifted on {host}"]
    for ch in state["changes"]:
        flag = " [SECURITY-SENSITIVE]" if ch["security_sensitive"] else ""
        lines.append(f"  - {ch['filename']}: {ch['action']}{flag}")
    console.emit(args.json, payload, "\n".join(lines))
    return console.EXIT_DIFF


def cmd_settings_apply(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        repo_dir, host, _, openbot_config = _resolve_context(cfg, args.shared_root)
        if args.pull and not args.dry_run:
            git_ops.git_pull_ff(repo_dir)
        state = _compute_settings_state(repo_dir, host, openbot_config, force_include_shared=True)
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)

    mode = args.mode
    if mode == "stage":
        try:
            stage_res = openbot_settings.stage_settings(
                _staged_settings_dir(args.shared_root),
                state["target_files"],
                shared_meta=state["shared_meta"],
                dry_run=bool(args.dry_run),
            )
        except _OP_ERRORS as exc:
            console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
            return _exit_code(exc)
        payload = {
            "ok": True,
            "mode": "stage",
            "host": host,
            "security_sensitive": state["security_sensitive"],
            **stage_res,
        }
        prefix = "dry-run stage" if args.dry_run else "staged"
        console.emit(
            args.json,
            payload,
            f"{prefix}: {len(stage_res['files'])} file(s) -> {stage_res['stage_dir']}",
        )
        return console.EXIT_OK

    if mode == "when-stopped" and not args.assume_stopped:
        liveness = openbot_settings.detect_openbot_running(openbot_config)
        if liveness["running"]:
            msg = "OpenBot is running; stop OpenBot first or use --mode stage"
            console.emit(
                args.json,
                {"ok": False, "status": "blocked", "reason": "openbot_running", "signals": liveness["signals"], "ask": msg},
                f"ASK: {msg}",
            )
            return console.EXIT_NEEDS_INPUT

    try:
        res = openbot_settings.apply_settings_files(
            openbot_config,
            state["target_files"],
            dry_run=bool(args.dry_run),
            backup=(mode != "preseed"),
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)
    payload = {
        "ok": True,
        "mode": mode,
        "host": host,
        "security_sensitive": state["security_sensitive"],
        **res,
    }
    prefix = f"dry-run settings-apply ({mode})" if args.dry_run else f"settings-apply ({mode})"
    console.emit(
        args.json,
        payload,
        f"{prefix}: {host} changed={res['changed']} files={len(res['changes'])}",
    )
    return console.EXIT_OK


def cmd_settings_apply_staged(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        _, host, _, openbot_config = _resolve_context(cfg, args.shared_root)
        res = openbot_settings.apply_staged_settings(
            _staged_settings_dir(args.shared_root),
            openbot_config,
            dry_run=bool(args.dry_run),
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)
    ok = res.get("status") != "failed" and res.get("status") != "invalid"
    payload = {"ok": ok, "host": host, **res}
    console.emit(args.json, payload, f"settings-apply-staged: {host} status={res.get('status')}")
    return console.EXIT_OK if ok else console.EXIT_ERROR


def cmd_settings_capture(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        repo_dir, host, agents_root, openbot_config = _resolve_context(cfg, args.shared_root)
        captured = openbot_settings.extract_capturable_settings(openbot_config)
        target_path = repo_dir / "hosts" / host / "settings.json"
        openbot_settings.reject_symlink_chain(target_path, stop_at=repo_dir)
        commit_result = None
        if not args.dry_run:
            files.atomic_write_json(target_path, captured, private=False)
            ops.run_fleet_check(repo_dir)
            if args.commit:
                commit_result = _commit_host_changes(
                    repo_dir,
                    host,
                    f"fleet: capture settings for {host}",
                    cfg=cfg,
                    git_name=args.git_name,
                    git_email=args.git_email,
                    trailers=args.trailer,
                    agents_root=agents_root,
                    openbot_config=openbot_config,
                )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)
    payload = {
        "ok": True,
        "dry_run": bool(args.dry_run),
        "host": host,
        "path": str(target_path),
        "settings": captured,
        "commit": commit_result,
    }
    label = "dry-run settings-capture" if args.dry_run else "settings-capture"
    console.emit(args.json, payload, f"{label}: {host} -> {target_path}")
    return console.EXIT_OK


def cmd_settings_rollback(args: argparse.Namespace) -> int:
    cfg, err = _load_cfg(args.shared_root)
    if err is not None:
        msg = f"run setup first ({cfg.get('error')})"
        console.emit(args.json, {"ok": False, "status": "not_configured", "ask": msg}, f"ASK: {msg}")
        return err
    try:
        _, host, _, openbot_config = _resolve_context(cfg, args.shared_root)
        res = openbot_settings.rollback_settings(
            openbot_config,
            backup_id=args.backup or "latest",
            dry_run=bool(args.dry_run),
        )
    except _OP_ERRORS as exc:
        console.emit(args.json, {"ok": False, "error": str(exc)}, f"error: {exc}")
        return _exit_code(exc)
    payload = {"ok": True, "host": host, **res}
    label = "dry-run settings-rollback" if args.dry_run else "settings-rollback"
    console.emit(args.json, payload, f"{label}: {host} backup={res['backup_id']} files={len(res['files'])}")
    return console.EXIT_OK


def cmd_uninstall(args: argparse.Namespace) -> int:
    return uninstall_mod.uninstall(
        SLUG,
        shared_root=args.shared_root,
        yes=bool(args.yes and not args.dry_run),
        as_json=args.json,
    )


def cmd_selftest(args: argparse.Namespace) -> int:
    selftest_script = SCRIPTS_DIR / "selftest.py"
    proc = subprocess.run([sys.executable, str(selftest_script)], check=False)
    return int(proc.returncode)


def build_parser() -> argparse.ArgumentParser:
    parser = console.Parser(prog="fleet-sync", description=SUMMARY)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(cmd: argparse.ArgumentParser) -> None:
        cmd.add_argument("--shared-root", default=None, help="explicit OpenBot Shared folder")
        cmd.add_argument("--json", action="store_true", help="emit JSON output")

    p_desc = sub.add_parser("describe", help=COMMANDS["describe"])
    add_common(p_desc)
    p_desc.set_defaults(func=cmd_describe)

    p_setup = sub.add_parser("setup", help=COMMANDS["setup"])
    add_common(p_setup)
    p_setup.add_argument("--fleet-repo-path", default="")
    p_setup.add_argument("--fleet-repo-url", default="")
    p_setup.add_argument("--host", default="")
    p_setup.add_argument("--agents-root", default="")
    p_setup.add_argument("--openbot-config", default="")
    p_setup.add_argument(
        "--git-email-domain",
        default="",
        help="optional DNS domain appended to auto-derived agent emails (<slug>@<host>.<domain>)",
    )
    p_setup.add_argument(
        "--allow-partial-local-scripts",
        action="store_true",
        help="allow setup to finish even if some agents have Local scripts disabled",
    )
    p_setup.add_argument("--dry-run", action="store_true", help="preview setup without writing files")
    p_setup.set_defaults(func=cmd_setup)

    p_status = sub.add_parser("status", help=COMMANDS["status"])
    add_common(p_status)
    p_status.set_defaults(func=cmd_status)

    p_verify = sub.add_parser("verify", help=COMMANDS["verify"])
    add_common(p_verify)
    p_verify.set_defaults(func=cmd_verify)

    p_gate = sub.add_parser("gate", help=COMMANDS["gate"])
    add_common(p_gate)
    p_gate.add_argument("--force", action="store_true")
    p_gate.add_argument("--dry-run", action="store_true", help="report the decision without updating state")
    p_gate.set_defaults(func=cmd_gate)

    p_reg = sub.add_parser("register", help=COMMANDS["register"])
    add_common(p_reg)
    p_reg.add_argument("--host", default="")
    p_reg.add_argument("--os", choices=("linux", "macos", "windows"), default="")
    p_reg.add_argument("--runtime", choices=("docker", "native"), default="")
    p_reg.add_argument("--dokploy-app", default="")
    p_reg.add_argument("--force", action="store_true", help="overwrite existing host registration")
    p_reg.add_argument("--prune", action="store_true", help="remove fleet agents no longer present on host")
    p_reg.add_argument("--pull", action="store_true")
    p_reg.add_argument("--commit", action="store_true")
    p_reg.add_argument("--git-name", default="")
    p_reg.add_argument("--git-email", default="")
    p_reg.add_argument("--trailer", action="append", default=[], help="optional commit trailer line (repeatable)")
    p_reg.add_argument("--dry-run", action="store_true")
    p_reg.set_defaults(func=cmd_register)

    p_unreg = sub.add_parser("unregister", help=COMMANDS["unregister"])
    add_common(p_unreg)
    p_unreg.add_argument("--host", default="")
    p_unreg.add_argument("--commit", action="store_true")
    p_unreg.add_argument("--git-name", default="")
    p_unreg.add_argument("--git-email", default="")
    p_unreg.add_argument("--trailer", action="append", default=[], help="optional commit trailer line (repeatable)")
    mode_unreg = p_unreg.add_mutually_exclusive_group()
    mode_unreg.add_argument("--yes", action="store_true", help="confirm removal from openbot-fleet")
    mode_unreg.add_argument("--dry-run", action="store_true", help="preview removal only (default)")
    p_unreg.set_defaults(func=cmd_unregister)

    p_leave = sub.add_parser("leave", help=COMMANDS["leave"])
    add_common(p_leave)
    p_leave.add_argument("--host", default="")
    p_leave.add_argument(
        "--keep-live-directives",
        action="store_true",
        help="strip only the fleet managed header while keeping shared/host rules in live AGENTS.md",
    )
    p_leave.add_argument("--commit", action="store_true")
    p_leave.add_argument("--git-name", default="")
    p_leave.add_argument("--git-email", default="")
    p_leave.add_argument("--trailer", action="append", default=[], help="optional commit trailer line (repeatable)")
    mode_leave = p_leave.add_mutually_exclusive_group()
    mode_leave.add_argument("--yes", action="store_true", help="confirm detaching host, removing hosts/<host>/, and cleaning skill data")
    mode_leave.add_argument("--dry-run", action="store_true", help="preview leave changes only (default)")
    p_leave.set_defaults(func=cmd_leave)

    p_apply = sub.add_parser("apply", help=COMMANDS["apply"])
    add_common(p_apply)
    p_apply.add_argument("--agent", default="")
    p_apply.add_argument("--pull", action="store_true")
    p_apply.add_argument("--dry-run", action="store_true")
    p_apply.set_defaults(func=cmd_apply)

    p_sync_sk = sub.add_parser("sync-skills", help=COMMANDS["sync-skills"])
    add_common(p_sync_sk)
    p_sync_sk.add_argument("--agent", default="")
    p_sync_sk.add_argument(
        "--prune",
        action="store_true",
        help="delete managed 50-skills/ files for removed/disabled skills instead of setting enabled: false",
    )
    p_sync_sk.add_argument("--commit", action="store_true")
    p_sync_sk.add_argument("--git-name", default="")
    p_sync_sk.add_argument("--git-email", default="")
    p_sync_sk.add_argument("--trailer", action="append", default=[], help="optional commit trailer line (repeatable)")
    p_sync_sk.add_argument("--dry-run", action="store_true")
    p_sync_sk.set_defaults(func=cmd_sync_skills)

    p_cap = sub.add_parser("capture", help=COMMANDS["capture"])
    add_common(p_cap)
    p_cap.add_argument("--agent", default="")
    p_cap.add_argument("--allow-standalone", action="store_true")
    p_cap.add_argument("--commit", action="store_true")
    p_cap.add_argument("--git-name", default="")
    p_cap.add_argument("--git-email", default="")
    p_cap.add_argument("--trailer", action="append", default=[], help="optional commit trailer line (repeatable)")
    p_cap.add_argument("--dry-run", action="store_true")
    p_cap.set_defaults(func=cmd_capture)

    p_sv = sub.add_parser("settings-verify", help=COMMANDS["settings-verify"])
    add_common(p_sv)
    p_sv.add_argument("--pull", action="store_true")
    p_sv.set_defaults(func=cmd_settings_verify)

    p_sa = sub.add_parser("settings-apply", help=COMMANDS["settings-apply"])
    add_common(p_sa)
    p_sa.add_argument("--mode", choices=("preseed", "stage", "when-stopped"), default="stage")
    p_sa.add_argument("--pull", action="store_true")
    p_sa.add_argument("--assume-stopped", action="store_true")
    p_sa.add_argument("--dry-run", action="store_true")
    p_sa.set_defaults(func=cmd_settings_apply)

    p_sas = sub.add_parser("settings-apply-staged", help=COMMANDS["settings-apply-staged"])
    add_common(p_sas)
    p_sas.add_argument("--dry-run", action="store_true")
    p_sas.set_defaults(func=cmd_settings_apply_staged)

    p_sc = sub.add_parser("settings-capture", help=COMMANDS["settings-capture"])
    add_common(p_sc)
    p_sc.add_argument("--commit", action="store_true")
    p_sc.add_argument("--git-name", default="")
    p_sc.add_argument("--git-email", default="")
    p_sc.add_argument("--trailer", action="append", default=[], help="optional commit trailer line (repeatable)")
    p_sc.add_argument("--dry-run", action="store_true")
    p_sc.set_defaults(func=cmd_settings_capture)

    p_sr = sub.add_parser("settings-rollback", help=COMMANDS["settings-rollback"])
    add_common(p_sr)
    p_sr.add_argument("--backup", default="latest")
    p_sr.add_argument("--dry-run", action="store_true")
    p_sr.set_defaults(func=cmd_settings_rollback)

    p_un = sub.add_parser("uninstall", help=COMMANDS["uninstall"])
    add_common(p_un)
    mode_un = p_un.add_mutually_exclusive_group()
    mode_un.add_argument("--dry-run", action="store_true")
    mode_un.add_argument("--yes", action="store_true")
    p_un.set_defaults(func=cmd_uninstall)

    p_st = sub.add_parser("selftest", help=COMMANDS["selftest"])
    p_st.set_defaults(func=cmd_selftest)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    raw = list(argv) if argv is not None else sys.argv[1:]
    parser = build_parser()
    args = parser.parse_args(raw)
    return audit.run_audited(SLUG, args, raw)


if __name__ == "__main__":
    raise SystemExit(main())
