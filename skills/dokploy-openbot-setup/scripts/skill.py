#!/usr/bin/env python3
"""Single entry point for the dokploy-openbot-setup skill.

Common commands: describe, setup, status, gate, verify, uninstall, selftest.
Capability commands: create, register, host-status, rename, delete.

Exit codes: 0 ok or ready, 1 error, 2 setup or answer needed, 3 verification mismatch.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import time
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
    env,
    files,
    gates,
    net,
    paths,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations.dokploy import (  # noqa: E402
    DokployResolutionError,
    api_from_config,
    find_compose,
    resolve_environment,
    resolve_project,
    resolve_provider,
)

import container_ops as ops  # noqa: E402

SLUG = "dokploy-openbot-setup"
VERSION = "1.3.0"
DEFAULT_BASE_IMAGE = "ghcr.io/nightly-labs/openbot:latest"
DEFAULT_COMPOSE_DIR_PATTERN = "docker/{slug}"
DOCKER_TEMPLATES_DIR = SCRIPTS_DIR.parent / "templates" / "docker"
DOCKER_TEMPLATE_FILES = ("docker-compose.yml", "Dockerfile", "apply_staged.py")
DOCKER_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
SAFE_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")
SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
COMPOSE_PATTERN_TOKEN_RE = re.compile(r"\{([^{}]*)\}")
SUMMARY = (
    "Provision and manage containerized OpenBot hosts on a Dokploy panel over "
    "its API: create compose apps, deploy, register with a one-time claim, "
    "rename, check host status, or remove apps and volumes."
)
DEFAULTS: dict[str, Any] = {
    "panel_url": "",
    "api_key_env": "DOKPLOY_API_KEY",
    "project": "",
    "environment": "",
    "provider": "",
    "service_name": "openbot",
    "container_work_dir": "",
    "template_owner": "",
    "template_repository": "",
    "template_repo_path": "",
    "compose_dir_pattern": DEFAULT_COMPOSE_DIR_PATTERN,
    "branch": "main",
    "compose_type": "docker-compose",
}
COMMANDS = {
    "describe": "print this skill signature as JSON",
    "setup": "configure panel, project, template repository, compose_dir_pattern, and container work dir",
    "status": "read-only readiness check against the Dokploy panel (and optional host)",
    "gate": "deterministic wake decision: missing config/key or changed fingerprint",
    "render-docker": "render docker-compose.yml and Dockerfile deterministically using compose_dir_pattern (--dry-run)",
    "create": "create and deploy a host compose app (--name required; --compose-path defaults from compose_dir_pattern; --dry-run)",
    "register": "register a deployed host with a one-time claim from stdin (--dry-run)",
    "host-status": "run openbot status inside a deployed host container",
    "rename": "change the host display name (--name and --slug|--compose-id required; --dry-run)",
    "delete": "delete the host compose app and optionally its volumes (--dry-run)",
    "verify": "re-read panel connectivity and optional target host status",
    "uninstall": "list then remove only this skill's managed data folder",
    "selftest": "run the offline end-to-end test suite",
}

RECONCILE_KEYS = (
    "sourceType",
    "githubId",
    "owner",
    "repository",
    "branch",
    "composePath",
    "composeType",
    "triggerType",
    "enableSubmodules",
    "env",
    "autoDeploy",
    "watchPaths",
)

REGISTER_SCRIPT = """server="${1:-}"
claim_file="${2:-}"

echo "== host $(hostname) =="
echo "== before =="
openbot status 2>&1 || true

if [ -z "$server" ]; then
  echo "error: no server name given"
elif [ -z "$claim_file" ] || [ ! -s "$claim_file" ]; then
  echo "error: no claim file given or missing"
else
  openbot login --claim --name "$server" < "$claim_file"
  echo "login exit=$?"
fi

rm -f "$claim_file" "$0" || true

echo "== after =="
openbot status 2>&1 || true
"""
RENAME_SCRIPT = """openbot name "$1" 2>&1
echo "--- status ---"
openbot status 2>&1
"""
STATUS_SCRIPT = "openbot status 2>&1\n"


def build_describe() -> dict[str, Any]:
    return {
        "name": SLUG,
        "version": VERSION,
        "summary": SUMMARY,
        "kind": "operator",
        "requires_config": True,
        "secret": {
            "config_key": "api_key_env",
            "default": "DOKPLOY_API_KEY",
            "stored_in": "OpenBot vault or process environment",
        },
        "config_keys": list(DEFAULTS),
        "references": ["references/panel-api.md"],
        "commands": COMMANDS,
        "skillkit": {
            "api": _SKILLKIT["api"],
            "version": _SKILLKIT["version"],
            "source": _SKILLKIT["source"],
            "path": _SKILLKIT["lib_dir"],
        },
        "exit_codes": {
            "0": "ok or ready",
            "1": "error or failed check",
            "2": "setup or answer needed",
            "3": "verification mismatch",
        },
    }


def _emit_error(as_json: bool, status: str, message: str, code: int = console.EXIT_ERROR) -> int:
    if as_json:
        console.print_json({"ok": False, "status": status, "error": message})
    else:
        print(f"error: {message}", file=sys.stderr)
    return code


def _ask(as_json: bool, status: str, ask_text: str, extra: dict[str, Any] | None = None) -> int:
    payload: dict[str, Any] = {"ok": False, "status": status, "ask": ask_text}
    if extra:
        payload.update(extra)
    console.emit(as_json, payload, f"ASK: {ask_text}")
    return console.EXIT_NEEDS_INPUT


def _panel_access_probe(shared_root: str | None) -> tuple[str, str]:
    try:
        raw = skill_config.read_raw("dokploy-panel-access", shared_root=shared_root)
    except Exception:
        return "", ""
    url = net.normalise_url(raw.get("panel_url"))
    key_env = str(raw.get("api_key_env") or "").strip()
    if key_env and not env.is_valid_env_name(key_env):
        key_env = ""
    return url, key_env


def _read_existing(shared_root: str | None) -> dict[str, Any]:
    path = paths.config_path(SLUG, shared_root)
    if not path.is_file():
        return {}
    return skill_config.read_raw(SLUG, shared_root=shared_root)


def load_config(shared_root: str | None = None) -> dict[str, Any]:
    data = skill_config.load(SLUG, DEFAULTS, shared_root=shared_root)
    env_url = (os.environ.get("DOKPLOY_URL") or os.environ.get("DOKPLOY_PANEL") or "").strip()
    if env_url:
        normalised_env = net.normalise_url(env_url)
        if not normalised_env:
            raise skill_config.ConfigMissing("DOKPLOY_URL/DOKPLOY_PANEL is not a valid panel address")
        data["panel_url"] = normalised_env
        data["panel_url_source"] = "env"
    else:
        normalised = net.normalise_url(data.get("panel_url"))
        if not normalised:
            raise skill_config.ConfigMissing("panel_url is missing or invalid; run setup")
        data["panel_url"] = normalised
        data["panel_url_source"] = "config"

    key_env = str(data.get("api_key_env") or "DOKPLOY_API_KEY").strip()
    if not env.is_valid_env_name(key_env):
        raise skill_config.ConfigMissing(f"api_key_env is not a valid key name: {key_env!r}")
    data["api_key_env"] = key_env

    for field in ("project", "template_owner", "template_repository", "branch", "service_name", "container_work_dir"):
        val = str(data.get(field) or "").strip()
        if not val:
            raise skill_config.ConfigMissing(f"{field} is missing; run setup")
        data[field] = val
    if not data["container_work_dir"].startswith("/"):
        raise skill_config.ConfigMissing("container_work_dir must be an absolute path inside the container")
    data["container_work_dir"] = data["container_work_dir"].rstrip("/") or "/"
    data["compose_type"] = str(data.get("compose_type") or "docker-compose").strip() or "docker-compose"
    data["template_repo_path"] = str(data.get("template_repo_path") or "").strip()
    raw_pattern = str(data.get("compose_dir_pattern") or DEFAULT_COMPOSE_DIR_PATTERN).strip()
    try:
        data["compose_dir_pattern"] = validate_compose_dir_pattern(raw_pattern)
    except ValueError as exc:
        raise skill_config.ConfigMissing(str(exc)) from None
    data["environment"] = str(data.get("environment") or "").strip()
    data["provider"] = str(data.get("provider") or "").strip()
    return data


def pad_tail(length: int) -> str:
    return str(1).zfill(max(0, 6 - length))


def account_name(display: str) -> str:
    slug = paths.slugify(display, max_len=None)
    if len(slug) < 6:
        slug += pad_tail(len(slug))
    return slug


def _normalize_display_and_slug(name: str) -> tuple[str, str]:
    display = " ".join(str(name).split())
    if not display:
        raise ValueError("--name is empty")
    raw_slug = paths.slugify(display, max_len=None)
    if not raw_slug:
        raise ValueError(f"'{display}' has no letters or digits to build an app name from")
    if len(raw_slug) < 6:
        display += pad_tail(len(raw_slug))
    if len(display) > 32:
        raise ValueError(f"'{display}' is {len(display)} characters; max is 32")
    folded_slug = paths.slugify(display, max_len=None)
    if len(folded_slug) > 32:
        raise ValueError(f"'{display}' becomes a {len(folded_slug)}-character server name; max is 32")
    return display, folded_slug


def names_for(name: str, slug_override: str | None = None, server_override: str | None = None) -> tuple[str, str, str]:
    display, folded_slug = _normalize_display_and_slug(name)
    slug = slug_override or folded_slug
    server = server_override or account_name(display)
    if not 6 <= len(server) <= 32:
        raise ValueError(f"server name '{server}' must be 6 to 32 characters")
    return display, slug, server


def template_fields(cfg: dict[str, Any], compose_path: str, owner: str | None = None, repository: str | None = None, branch: str | None = None) -> dict[str, Any]:
    return {
        "sourceType": "github",
        "owner": (owner if owner is not None else cfg["template_owner"]).strip(),
        "repository": (repository if repository is not None else cfg["template_repository"]).strip(),
        "branch": (branch if branch is not None else cfg["branch"]).strip(),
        "composePath": compose_path,
        "composeType": cfg.get("compose_type") or "docker-compose",
        "enableSubmodules": False,
    }


def reconcile(api: Api, compose_id: str, payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    update: dict[str, Any] = {"composeId": compose_id}
    for key in RECONCILE_KEYS:
        if key in payload:
            update[key] = payload[key]
    api.post("compose.update", update)
    record = api.get("compose.one", composeId=compose_id)
    warnings = [
        f"{key}: wanted {payload[key]!r}, got {record.get(key)!r}"
        for key in RECONCILE_KEYS
        if key in payload and record.get(key) != payload[key]
    ]
    return record, warnings


def wait_for_deploy(api: Api, compose_id: str, minutes: float, poll_interval: float = 10.0) -> tuple[str, dict[str, Any]]:
    deadline = time.time() + minutes * 60
    last: str | None = None
    while time.time() < deadline:
        record = api.get("compose.one", composeId=compose_id)
        status = str(record.get("composeStatus") or "")
        if status != last:
            last = status
        if status in ("done", "error"):
            return status, record
        time.sleep(poll_interval)
    return "timeout", api.get("compose.one", composeId=compose_id)


def resolve_compose(api: Api, cfg: dict[str, Any], app_name: str | None = None, compose_id: str | None = None) -> dict[str, Any]:
    if compose_id:
        return api.get("compose.one", composeId=compose_id)
    if not app_name:
        raise ValueError("give --name, --slug, or --compose-id")
    project = resolve_project(api, cfg["project"])
    compose = find_compose(project, app_name)
    if not compose:
        raise DokployResolutionError(f"no compose app named '{app_name}' in '{project.get('name')}'")
    return api.get("compose.one", composeId=compose["composeId"])


def resolve_target(api: Api, cfg: dict[str, Any], app_name: str | None = None, compose_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    compose = resolve_compose(api, cfg, app_name, compose_id)
    container = ops.find_container(api, str(compose.get("appName") or ""))
    if not container:
        raise DokployResolutionError(f"no container found for app '{compose.get('appName')}'; deploy it first")
    return compose, container


def shows_name(output: str, name: str) -> bool:
    return re.search(rf"^Server:\s*{re.escape(name)}\b", output, re.MULTILINE) is not None


def registration_state(output: str, server_name: str) -> bool:
    before_after, marker, after = output.partition("== after ==")
    if not marker:
        return False
    login_ok = re.search(r"^login exit=0$", before_after, re.MULTILINE) is not None
    signed_out = "signed out" in after
    named = shows_name(after, server_name)
    return login_ok and named and not signed_out


def apply_display_name(
    api: Api,
    container_id: str,
    compose_id: str,
    service_name: str,
    display: str,
    timeout: float,
    work_dir: str,
) -> tuple[str, list[tuple[str, str]]]:
    cleanup_warnings: list[tuple[str, str]] = []
    try:
        output = ops.run_script(
            api,
            container_id,
            compose_id,
            service_name,
            RENAME_SCRIPT,
            work_dir,
            args=[display],
            timeout=timeout,
        )
    finally:
        cleanup_warnings = ops.blank_helpers(api, container_id, work_dir)
    return output, cleanup_warnings


def _target_slug(name: str | None, slug: str | None) -> str | None:
    if slug:
        return slug.strip()
    if name:
        try:
            _, folded_slug = _normalize_display_and_slug(name)
            return folded_slug
        except ValueError:
            return paths.slugify(name, max_len=None) or None
    return None


def cmd_describe(_args: Any) -> int:
    console.print_json(build_describe())
    return console.EXIT_OK


def cmd_setup(args: Any) -> int:
    shared_root = getattr(args, "shared_root", None)
    try:
        cfg_file = paths.config_path(SLUG, shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(getattr(args, "json", False), "setup", exc)

    try:
        existing = _read_existing(shared_root)
    except skill_config.ConfigMissing as exc:
        return _emit_error(args.json, "invalid_config", str(exc))

    values = dict(DEFAULTS)
    for key, val in existing.items():
        if val not in (None, ""):
            values[key] = val

    panel_url_arg = getattr(args, "url", None)
    if panel_url_arg is not None:
        cleaned = net.normalise_url(panel_url_arg)
        if not cleaned:
            return _emit_error(args.json, "invalid_value", f"not a panel address: {panel_url_arg!r}")
        values["panel_url"] = cleaned

    if not values.get("panel_url"):
        env_url = net.normalise_url(os.environ.get("DOKPLOY_URL") or os.environ.get("DOKPLOY_PANEL") or "")
        probed_url, probed_key = _panel_access_probe(shared_root)
        values["panel_url"] = env_url or probed_url
        if probed_key and not existing.get("api_key_env") and getattr(args, "api_key_env", None) is None:
            values["api_key_env"] = probed_key

    if getattr(args, "api_key_env", None) is not None:
        key_name = str(args.api_key_env).strip()
        if not env.is_valid_env_name(key_name):
            return _emit_error(args.json, "invalid_value", f"not a valid key name: {key_name!r}")
        values["api_key_env"] = key_name

    for flag, key in (
        ("project", "project"),
        ("environment", "environment"),
        ("provider", "provider"),
        ("service_name", "service_name"),
        ("container_work_dir", "container_work_dir"),
        ("template_owner", "template_owner"),
        ("template_repository", "template_repository"),
        ("template_repo_path", "template_repo_path"),
        ("compose_dir_pattern", "compose_dir_pattern"),
        ("branch", "branch"),
        ("compose_type", "compose_type"),
    ):
        val = getattr(args, flag, None)
        if val is not None:
            values[key] = str(val).strip()

    if not values.get("panel_url"):
        return _ask(
            args.json,
            "input_needed",
            "what is the Dokploy panel URL? Pass --url https://dokploy.example.com",
            {"field": "panel_url"},
        )
    if not str(values.get("project") or "").strip():
        return _ask(
            args.json,
            "input_needed",
            "which Dokploy project should hold OpenBot hosts? Pass --project <name>",
            {"field": "project"},
        )
    if not str(values.get("template_owner") or "").strip() or not str(values.get("template_repository") or "").strip():
        return _ask(
            args.json,
            "input_needed",
            "which GitHub owner and repository hold the compose template? Pass --template-owner <owner> --template-repository <repo>",
            {"field": "template_repository"},
        )
    work_dir = str(values.get("container_work_dir") or "").strip()
    if not work_dir:
        return _ask(
            args.json,
            "input_needed",
            "what is the absolute container work folder (persistent volume / WORKDIR) inside the host container? Pass --container-work-dir <path>",
            {"field": "container_work_dir"},
        )
    if not work_dir.startswith("/"):
        return _emit_error(args.json, "invalid_value", f"container_work_dir must be an absolute path inside the container, got {work_dir!r}")
    values["container_work_dir"] = work_dir.rstrip("/") or "/"
    values["service_name"] = str(values.get("service_name") or "openbot").strip() or "openbot"
    values["branch"] = str(values.get("branch") or "main").strip() or "main"
    values["compose_type"] = str(values.get("compose_type") or "docker-compose").strip() or "docker-compose"
    values["template_repo_path"] = str(values.get("template_repo_path") or "").strip()
    raw_pattern = str(values.get("compose_dir_pattern") or DEFAULT_COMPOSE_DIR_PATTERN).strip()
    try:
        values["compose_dir_pattern"] = validate_compose_dir_pattern(raw_pattern)
    except ValueError as exc:
        return _emit_error(args.json, "invalid_value", str(exc))

    if not net.normalise_url(values["panel_url"]):
        return _emit_error(args.json, "invalid_value", f"not a panel address: {values['panel_url']!r}")
    if not env.is_valid_env_name(values["api_key_env"]):
        return _emit_error(args.json, "invalid_value", f"not a valid key name: {values['api_key_env']!r}")

    dry_run = bool(getattr(args, "dry_run", False))
    cfg_target = paths.config_path(SLUG, shared_root=shared_root)
    manifest_target = paths.manifest_path(SLUG, shared_root=shared_root)
    would_write: list[str] = []
    if existing != values or not cfg_target.is_file():
        would_write.append(str(cfg_target))
    if not manifest_target.is_file() or would_write:
        would_write.append(str(manifest_target))
    saved = cfg_target if dry_run else skill_config.save(SLUG, values, shared_root=shared_root)
    manifest = manifest_target if dry_run else skill_config.write_manifest(SLUG, shared_root=shared_root)
    key_status = env.api_key_status(values["api_key_env"])

    if not key_status.get("present"):
        ask_text = (
            f"{'would save' if dry_run else 'config saved at'} {saved}, but {values['api_key_env']} is {key_status.get('source')}; "
            "provide it via openbot.request_api_key or command environment"
        )
        return _ask(
            args.json,
            "api_key_needed",
            ask_text,
            {
                **({"dry_run": True, "would_write": would_write} if dry_run else {}),
                "config": str(saved),
                "manifest": str(manifest),
                "api_key": {k: v for k, v in key_status.items() if k != "path"},
            },
        )

    payload = {
        "ok": True,
        **({"dry_run": True, "would_write": would_write} if dry_run else {}),
        "status": "ready",
        "config": str(saved),
        "manifest": str(manifest),
        "panel_url": values["panel_url"],
        "project": values["project"],
        "template": f"{values['template_owner']}/{values['template_repository']}@{values['branch']}",
        "compose_dir_pattern": values["compose_dir_pattern"],
        "api_key": {"name": values["api_key_env"], "source": key_status["source"], "present": True},
    }
    line = (
        f"{'dry-run ' if dry_run else ''}ready: {values['panel_url']} project={values['project']} "
        f"template={payload['template']} key={values['api_key_env']} ({key_status['source']})"
    )
    console.emit(args.json, payload, line)
    return console.EXIT_OK


def _check_readiness(args: Any) -> tuple[int, dict[str, Any]]:
    shared_root = getattr(args, "shared_root", None)
    try:
        cfg = load_config(shared_root)
    except paths.PathError as exc:
        return console.EXIT_NEEDS_INPUT, {"ok": False, "status": "shared_root_needed", "ask": str(exc)}
    except skill_config.ConfigMissing as exc:
        return console.EXIT_NEEDS_INPUT, {"ok": False, "status": "setup_needed", "ask": str(exc)}

    key_status = env.api_key_status(cfg["api_key_env"])
    if not key_status.get("present"):
        return console.EXIT_NEEDS_INPUT, {
            "ok": False,
            "status": "api_key_needed",
            "ask": f"{cfg['api_key_env']} is {key_status.get('source')}; resolve via OpenBot vault or env",
            "api_key": {"name": cfg["api_key_env"], "source": key_status.get("source"), "present": False},
        }

    try:
        api, key_source = api_from_config(cfg)
        project = resolve_project(api, cfg["project"])
        environment = resolve_environment(project, cfg["environment"] or None)
        provider = resolve_provider(api, cfg["provider"] or None)
    except (net.NetError, DokployResolutionError) as exc:
        return console.EXIT_ERROR, {
            "ok": False,
            "status": "panel_error",
            "error": str(exc),
            "panel_url": cfg["panel_url"],
        }

    payload: dict[str, Any] = {
        "ok": True,
        "status": "ready",
        "panel_url": cfg["panel_url"],
        "project": {"name": project.get("name"), "projectId": project.get("projectId")},
        "environment": {"name": environment.get("name"), "environmentId": environment.get("environmentId")},
        "provider": {"githubId": provider.get("githubId"), "name": (provider.get("gitProvider") or {}).get("name")},
        "template": f"{cfg['template_owner']}/{cfg['template_repository']}@{cfg['branch']}",
        "api_key": {"name": cfg["api_key_env"], "source": key_source, "present": True},
    }

    slug = _target_slug(getattr(args, "name", None), getattr(args, "slug", None))
    compose_id = getattr(args, "compose_id", None)
    if slug or compose_id:
        try:
            compose = resolve_compose(api, cfg, slug, compose_id)
            container = ops.find_container(api, str(compose.get("appName") or ""))
        except (net.NetError, DokployResolutionError, ValueError) as exc:
            return console.EXIT_ERROR, {"ok": False, "status": "target_error", "error": str(exc)}
        payload["target"] = {
            "name": compose.get("name"),
            "composeId": compose.get("composeId"),
            "appName": compose.get("appName"),
            "composeStatus": compose.get("composeStatus"),
            "containerId": (container or {}).get("containerId"),
            "containerState": (container or {}).get("state"),
        }
    return console.EXIT_OK, payload


def cmd_status(args: Any) -> int:
    code, payload = _check_readiness(args)
    if code == console.EXIT_NEEDS_INPUT:
        return _ask(args.json, str(payload["status"]), str(payload.get("ask") or "setup needed"), payload)
    if code != console.EXIT_OK:
        return _emit_error(args.json, str(payload.get("status") or "error"), str(payload.get("error") or "failed"), code=code)
    line = (
        f"ready: {payload['panel_url']} project={payload['project']['name']} "
        f"env={payload['environment']['name']}"
    )
    if "target" in payload:
        target = payload["target"]
        line += f" target={target['name']} ({target['composeStatus']}, {target['containerState']})"
    console.emit(args.json, payload, line)
    return console.EXIT_OK


def cmd_verify(args: Any) -> int:
    code, payload = _check_readiness(args)
    if code != console.EXIT_OK:
        out = {"ok": False, "status": "mismatch", "detail": payload}
        console.emit(args.json, out, f"mismatch: {payload.get('error') or payload.get('ask')}")
        return console.EXIT_DIFF
    if "target" in payload:
        target = payload["target"]
        if target.get("composeStatus") != "done" or target.get("containerState") != "running":
            out = {"ok": False, "status": "mismatch", "target": target}
            console.emit(args.json, out, f"mismatch: target {target.get('name')} is {target.get('composeStatus')}/{target.get('containerState')}")
            return console.EXIT_DIFF
    out = {**payload, "verified": True}
    console.emit(args.json, out, f"verified: {payload['panel_url']} project={payload['project']['name']}")
    return console.EXIT_OK


def cmd_gate(args: Any) -> int:
    shared_root = getattr(args, "shared_root", None)
    try:
        paths.config_home(shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(getattr(args, "json", False), "gate", exc)

    blockers: list[str] = []
    fp_data: dict[str, Any] = {}
    try:
        cfg = load_config(shared_root)
    except skill_config.ConfigMissing as exc:
        blockers.append(f"setup needed: {exc}")
        fp_data = {"setup": "missing"}
    else:
        key_status = env.api_key_status(cfg["api_key_env"])
        if not key_status.get("present"):
            blockers.append(f"API key {cfg['api_key_env']} is {key_status.get('source')}")
        fp_data = {
            "panel_url": cfg["panel_url"],
            "api_key_env": cfg["api_key_env"],
            "key_source": key_status.get("source"),
            "project": cfg["project"],
            "environment": cfg["environment"],
            "provider": cfg["provider"],
            "template_owner": cfg["template_owner"],
            "template_repository": cfg["template_repository"],
            "branch": cfg["branch"],
            "container_work_dir": cfg["container_work_dir"],
        }
        vault_path = key_status.get("path")
        if isinstance(vault_path, str) and vault_path:
            fp_data["vault_hash"] = gates.fingerprint_files([vault_path])

    gates.run_gate(
        SLUG,
        "readiness",
        fingerprint_value=gates.fingerprint(fp_data),
        blockers=blockers,
        force=bool(getattr(args, "force", False)),
        read_only=bool(getattr(args, "dry_run", False)),
        shared_root=shared_root,
    )
    return console.EXIT_OK


def cmd_create(args: Any) -> int:
    shared_root = getattr(args, "shared_root", None)
    try:
        cfg = load_config(shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(getattr(args, "json", False), "create", exc)
    except skill_config.ConfigMissing as exc:
        return _ask(args.json, "setup_needed", str(exc))

    try:
        display, name, server_name = names_for(args.name, args.slug, args.server_name)
    except ValueError as exc:
        return _emit_error(args.json, "invalid_name", str(exc))

    explicit_compose_path = str(getattr(args, "compose_path", None) or "").strip()
    if explicit_compose_path:
        compose_path = explicit_compose_path
    else:
        try:
            _rel_dir, compose_path = resolve_compose_paths(name, cfg["compose_dir_pattern"])
        except ValueError as exc:
            return _emit_error(args.json, "invalid_compose_dir_pattern", str(exc))

    template = template_fields(cfg, compose_path, args.owner, args.repository, args.branch)
    project_name = args.project or cfg["project"]
    env_name = args.environment if args.environment is not None else (cfg["environment"] or None)
    provider_name = args.provider if args.provider is not None else (cfg["provider"] or None)

    if args.dry_run:
        plan = {
            "ok": True,
            "dry_run": True,
            "panel_url": cfg["panel_url"],
            "project": project_name,
            "environment": env_name or "<default>",
            "provider": provider_name or "<sole-provider>",
            "display_name": display,
            "slug": name,
            "server_name": server_name,
            "app_name": f"openbot-{name}",
            "deploy": bool(args.deploy),
            "template": template,
        }
        console.emit(
            args.json,
            plan,
            f"dry run: would create '{name}' (appName=openbot-{name}) in '{project_name}' from {template['owner']}/{template['repository']}:{compose_path}",
        )
        return console.EXIT_OK

    try:
        api, _source = api_from_config(cfg)
    except env.KeyMissing as exc:
        return _ask(args.json, "api_key_needed", str(exc))

    try:
        project = resolve_project(api, project_name)
        environment = resolve_environment(project, env_name)
        provider = resolve_provider(api, provider_name)
        target_app_name = f"openbot-{name}"
        existing = find_compose(project, name)
        if existing is not None:
            existing_label = str(existing.get("name") or name)
            return _emit_error(
                args.json,
                "already_exists",
                f"'{name}' conflicts with existing compose '{existing_label}' in project '{project.get('name')}'",
            )
        for environment_doc in project.get("environments") or []:
            for compose_doc in environment_doc.get("compose") or []:
                if str(compose_doc.get("appName") or "").strip().lower() == target_app_name:
                    return _emit_error(
                        args.json,
                        "already_exists",
                        f"appName '{target_app_name}' is already used by compose '{compose_doc.get('name')}' in project '{project.get('name')}'",
                    )
        existing_container = ops.find_container(api, target_app_name)
        if existing_container is not None:
            container_name = str(
                existing_container.get("name") or existing_container.get("containerId") or target_app_name
            )
            return _emit_error(
                args.json,
                "container_exists",
                f"container '{container_name}' already matches '{target_app_name}'; aborting before compose.create",
            )

        payload = dict(template)
        payload.update(
            {
                "name": name,
                "appName": target_app_name,
                "environmentId": environment["environmentId"],
                "githubId": provider["githubId"],
                "env": "",
                "autoDeploy": False,
                "watchPaths": [],
                "triggerType": "push",
            }
        )
        created = api.post("compose.create", payload)
        compose_id = str(created.get("composeId") or created.get("id") or "")
        if not compose_id:
            return _emit_error(args.json, "create_failed", f"compose.create returned no composeId: {str(created)[:200]}")

        record, warnings = reconcile(api, compose_id, payload)
        app_name = str(record.get("appName") or f"openbot-{name}")
        status = str(record.get("composeStatus") or "")
        container = None
        if args.deploy:
            api.post("compose.deploy", {"composeId": compose_id})
            status, record = wait_for_deploy(api, compose_id, args.wait, poll_interval=args.poll_interval)
            app_name = str(record.get("appName") or app_name)
            container = ops.find_container(api, app_name)
    except (net.NetError, DokployResolutionError) as exc:
        return _emit_error(args.json, "panel_error", str(exc))

    service_name = cfg["service_name"]
    result: dict[str, Any] = {
        "ok": status != "error" and status != "timeout",
        "name": name,
        "display_name": display,
        "account_name": server_name,
        "composeId": compose_id,
        "appName": app_name,
        "composeStatus": status,
        "container": (container or {}).get("name") or f"{app_name}-{service_name}-1",
        "volume": f"{app_name}_openbot_data",
        "warnings": warnings,
    }
    if args.deploy:
        result["running"] = bool(container and container.get("state") == "running")
        result["containerId"] = (container or {}).get("containerId")
    line = f"created '{name}' composeId={compose_id} appName={app_name} status={status}"
    console.emit(args.json, result, line)
    return console.EXIT_OK if result["ok"] else console.EXIT_ERROR


def _read_claim_stdin() -> str:
    if sys.stdin.isatty():
        raise ValueError(
            "pipe the claim on stdin with --claim-stdin (never save a claim to a file or shell history)"
        )
    raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode("utf-8")
    claim = raw.decode("utf-8", errors="replace").strip()
    if not claim:
        raise ValueError("no claim received on standard input")
    return claim


def cmd_register(args: Any) -> int:
    shared_root = getattr(args, "shared_root", None)
    try:
        cfg = load_config(shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(getattr(args, "json", False), "register", exc)
    except skill_config.ConfigMissing as exc:
        return _ask(args.json, "setup_needed", str(exc))

    if not args.name and not args.slug and not args.compose_id:
        return _emit_error(args.json, "invalid_args", "give --name, --slug, or --compose-id")

    if args.name:
        try:
            display, slug, default_server = names_for(args.name, args.slug, args.server_name)
        except ValueError as exc:
            return _emit_error(args.json, "invalid_name", str(exc))
    else:
        slug = str(args.slug or "").strip()
        default_server = str(args.server_name or (account_name(slug) if slug else "")).strip()
        display = default_server

    if args.dry_run:
        plan = {
            "ok": True,
            "dry_run": True,
            "slug": slug or None,
            "composeId": args.compose_id,
            "account_name": default_server or None,
            "display_name": display or None,
            "work_dir": cfg["container_work_dir"],
            "service_name": args.service_name or cfg["service_name"],
        }
        console.emit(args.json, plan, f"dry run: would register '{default_server or args.compose_id}' via container_work_dir={cfg['container_work_dir']}")
        return console.EXIT_OK

    if not args.claim_stdin:
        return _emit_error(args.json, "claim_required", "pass --claim-stdin and pipe the one-time claim on stdin")
    try:
        claim = _read_claim_stdin()
    except ValueError as exc:
        return _emit_error(args.json, "claim_required", str(exc))

    try:
        api, _source = api_from_config(cfg)
    except env.KeyMissing as exc:
        return _ask(args.json, "api_key_needed", str(exc))

    try:
        compose, container = resolve_target(api, cfg, slug or None, args.compose_id)
    except (net.NetError, DokployResolutionError, ValueError) as exc:
        return _emit_error(args.json, "target_error", str(exc))

    if container.get("state") != "running":
        return _emit_error(args.json, "container_not_running", f"container of '{compose.get('name')}' is {container.get('state')}; start it first")

    if not default_server:
        base_name = str(compose.get("name") or "")
        default_server = account_name(base_name)
        display = default_server

    service_name = args.service_name or cfg["service_name"]
    work_dir = cfg["container_work_dir"]
    helper = ops.helper_paths(work_dir)
    container_id = str(container["containerId"])
    compose_id = str(compose["composeId"])

    cleanup_warnings: list[tuple[str, str]] = []
    try:
        ops.write_file(api, container_id, helper["claim"], claim)
        try:
            output = ops.run_script(
                api,
                container_id,
                compose_id,
                service_name,
                REGISTER_SCRIPT,
                work_dir,
                args=[default_server, helper["claim"]],
                timeout=args.timeout,
            )
        finally:
            cleanup_warnings = ops.blank_helpers(api, container_id, work_dir)
    except (net.NetError, TimeoutError) as exc:
        return _emit_error(args.json, "register_failed", str(exc))

    if not registration_state(output, default_server):
        return _emit_error(args.json, "register_failed", "host still reports signed out or missing server line after login")

    renamed_applied = False
    if display and display != default_server:
        try:
            renamed, rename_cleanup = apply_display_name(api, container_id, compose_id, service_name, display, args.timeout, work_dir)
            cleanup_warnings.extend(rename_cleanup)
        except (net.NetError, TimeoutError) as exc:
            return _emit_error(args.json, "rename_failed", str(exc))
        if not shows_name(renamed, display):
            return _emit_error(args.json, "rename_failed", f"signed in, but display name stayed '{default_server}'")
        renamed_applied = True

    result: dict[str, Any] = {
        "ok": True,
        "status": "registered",
        "composeId": compose_id,
        "appName": compose.get("appName"),
        "account_name": default_server,
        "display_name": display if renamed_applied else default_server,
    }
    if cleanup_warnings:
        result["warnings"] = [f"could not clear {path}: {err}" for path, err in cleanup_warnings]
    console.emit(args.json, result, f"registered '{result['display_name']}' on {compose.get('appName')}")
    return console.EXIT_OK


def cmd_host_status(args: Any) -> int:
    shared_root = getattr(args, "shared_root", None)
    try:
        cfg = load_config(shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(getattr(args, "json", False), "host-status", exc)
    except skill_config.ConfigMissing as exc:
        return _ask(args.json, "setup_needed", str(exc))

    try:
        api, _source = api_from_config(cfg)
    except env.KeyMissing as exc:
        return _ask(args.json, "api_key_needed", str(exc))

    slug = _target_slug(args.name, args.slug)
    try:
        compose, container = resolve_target(api, cfg, slug, args.compose_id)
    except (net.NetError, DokployResolutionError, ValueError) as exc:
        return _emit_error(args.json, "target_error", str(exc))

    service_name = args.service_name or cfg["service_name"]
    work_dir = cfg["container_work_dir"]
    container_id = str(container["containerId"])
    compose_id = str(compose["composeId"])
    cleanup_warnings: list[tuple[str, str]] = []
    try:
        try:
            output = ops.run_script(
                api,
                container_id,
                compose_id,
                service_name,
                STATUS_SCRIPT,
                work_dir,
                timeout=args.timeout,
            )
        finally:
            cleanup_warnings = ops.blank_helpers(api, container_id, work_dir)
    except (net.NetError, TimeoutError) as exc:
        return _emit_error(args.json, "status_failed", str(exc))

    cleaned = output.replace("== done ==", "").strip()
    payload: dict[str, Any] = {
        "ok": True,
        "composeId": compose_id,
        "appName": compose.get("appName"),
        "output": cleaned,
    }
    if cleanup_warnings:
        payload["warnings"] = [f"could not clear {path}: {err}" for path, err in cleanup_warnings]
    console.emit(
        args.json,
        payload,
        cleaned,
    )
    return console.EXIT_OK


def cmd_rename(args: Any) -> int:
    shared_root = getattr(args, "shared_root", None)
    try:
        cfg = load_config(shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(getattr(args, "json", False), "rename", exc)
    except skill_config.ConfigMissing as exc:
        return _ask(args.json, "setup_needed", str(exc))

    slug = str(args.slug).strip() if args.slug else None
    compose_id = str(args.compose_id).strip() if args.compose_id else None
    if not slug and not compose_id:
        return _emit_error(args.json, "invalid_args", "give --slug or --compose-id to identify the target host")

    try:
        display, _ = _normalize_display_and_slug(args.name)
    except ValueError as exc:
        return _emit_error(args.json, "invalid_name", str(exc))

    if args.dry_run:
        console.emit(
            args.json,
            {"ok": True, "dry_run": True, "slug": slug, "composeId": compose_id, "display_name": display},
            f"dry run: would set display name '{display}' on '{slug or compose_id}'",
        )
        return console.EXIT_OK

    try:
        api, _source = api_from_config(cfg)
    except env.KeyMissing as exc:
        return _ask(args.json, "api_key_needed", str(exc))

    try:
        compose, container = resolve_target(api, cfg, slug, compose_id)
    except (net.NetError, DokployResolutionError, ValueError) as exc:
        return _emit_error(args.json, "target_error", str(exc))

    if container.get("state") != "running":
        return _emit_error(args.json, "container_not_running", f"container of '{compose.get('name')}' is {container.get('state')}; start it first")

    service_name = args.service_name or cfg["service_name"]
    work_dir = cfg["container_work_dir"]
    try:
        output, cleanup_warnings = apply_display_name(
            api,
            str(container["containerId"]),
            str(compose["composeId"]),
            service_name,
            display,
            args.timeout,
            work_dir,
        )
    except (net.NetError, TimeoutError) as exc:
        return _emit_error(args.json, "rename_failed", str(exc))

    if not shows_name(output, display):
        return _emit_error(args.json, "rename_failed", f"host did not take display name '{display}'")

    result: dict[str, Any] = {
        "ok": True,
        "composeId": compose.get("composeId"),
        "appName": compose.get("appName"),
        "display_name": display,
    }
    if cleanup_warnings:
        result["warnings"] = [f"could not clear {path}: {err}" for path, err in cleanup_warnings]
    console.emit(args.json, result, f"renamed '{compose.get('appName')}' to '{display}'")
    return console.EXIT_OK


def cmd_delete(args: Any) -> int:
    shared_root = getattr(args, "shared_root", None)
    try:
        cfg = load_config(shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(getattr(args, "json", False), "delete", exc)
    except skill_config.ConfigMissing as exc:
        return _ask(args.json, "setup_needed", str(exc))

    slug = _target_slug(args.name, args.slug)
    if not slug and not args.compose_id:
        return _emit_error(args.json, "invalid_args", "give --name, --slug, or --compose-id")

    if args.dry_run:
        console.emit(
            args.json,
            {
                "ok": True,
                "dry_run": True,
                "slug": slug,
                "composeId": args.compose_id,
                "delete_volumes": bool(args.delete_volumes),
            },
            f"dry run: would delete compose app '{slug or args.compose_id}' (delete_volumes={bool(args.delete_volumes)})",
        )
        return console.EXIT_OK

    try:
        api, _source = api_from_config(cfg)
    except env.KeyMissing as exc:
        return _ask(args.json, "api_key_needed", str(exc))

    try:
        compose = resolve_compose(api, cfg, slug, args.compose_id)
        compose_id = str(compose["composeId"])
        app_name = str(compose.get("appName") or "")
        name = str(compose.get("name") or "")
        api.post("compose.delete", {"composeId": compose_id, "deleteVolumes": bool(args.delete_volumes)})

        deadline = time.time() + args.timeout
        gone = False
        containers: list[dict[str, Any]] = []
        while time.time() < deadline:
            try:
                api.get("compose.one", composeId=compose_id)
                gone = False
            except net.HttpError as exc:
                if exc.status != 404:
                    raise
                gone = True
            containers = ops.list_containers(api, app_name) if app_name else []
            if gone and not containers:
                break
            time.sleep(args.poll_interval)
    except (net.NetError, DokployResolutionError, ValueError) as exc:
        return _emit_error(args.json, "delete_failed", str(exc))

    if not gone or containers:
        return _emit_error(args.json, "delete_incomplete", f"app '{name}' still present (gone={gone}, containers={len(containers)})")

    result = {
        "ok": True,
        "status": "deleted",
        "name": name,
        "composeId": compose_id,
        "appName": app_name,
        "delete_volumes": bool(args.delete_volumes),
    }
    suffix = "with its volumes" if args.delete_volumes else "volumes kept"
    console.emit(args.json, result, f"deleted '{name}' ({app_name}; {suffix})")
    return console.EXIT_OK


def validate_compose_dir_pattern(pattern: str) -> str:
    """Validate a relative POSIX per-host directory pattern containing ``{slug}``."""
    raw = str(pattern or "").strip()
    if not raw:
        raise ValueError("compose_dir_pattern must not be empty")
    if "\\" in raw or any(ch.isspace() for ch in raw):
        raise ValueError(f"compose_dir_pattern must not contain backslashes or whitespace: {raw!r}")
    normalized = raw[2:] if raw.startswith("./") else raw
    normalized = normalized.rstrip("/")
    if not normalized or normalized.startswith("/"):
        raise ValueError(f"compose_dir_pattern must be a relative path: {raw!r}")
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"compose_dir_pattern must not contain empty, '.', or '..' segments: {raw!r}")
    tokens = COMPOSE_PATTERN_TOKEN_RE.findall(normalized)
    if "slug" not in tokens:
        raise ValueError("compose_dir_pattern must include '{slug}' so hosts never share one compose directory")
    unknown = sorted({tok for tok in tokens if tok != "slug"})
    if unknown:
        raise ValueError(f"compose_dir_pattern has unsupported placeholder(s): {', '.join(unknown)}")
    remainder = COMPOSE_PATTERN_TOKEN_RE.sub("", normalized)
    if "{" in remainder or "}" in remainder:
        raise ValueError(f"compose_dir_pattern has malformed braces: {raw!r}")
    return normalized


def resolve_compose_paths(slug: str, pattern: str = DEFAULT_COMPOSE_DIR_PATTERN) -> tuple[str, str]:
    """Return ``(relative_dir, compose_path)`` for ``slug`` using ``pattern``."""
    if not SAFE_SLUG_RE.match(slug):
        raise ValueError(f"invalid host slug: {slug!r}")
    clean_pattern = validate_compose_dir_pattern(pattern)
    rel_dir = clean_pattern.replace("{slug}", slug)
    return rel_dir, f"./{rel_dir}/docker-compose.yml"


def docker_names(slug: str) -> dict[str, str]:
    """Return deterministic host-derived Docker names for ``slug``."""
    base = f"openbot-{slug}"
    return {
        "project": base,
        "image": f"{base}:latest",
        "container": base,
        "hostname": base,
        "network": f"{base}-net",
        "volume": f"{base}-data",
    }


def render_docker_template(text: str, values: dict[str, str]) -> str:
    """Substitute only whitelisted ``{{key}}`` placeholders from ``values``."""
    unknown: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            unknown.append(key)
            return match.group(0)
        return values[key]

    rendered = DOCKER_PLACEHOLDER_RE.sub(_replace, text)
    if unknown:
        raise ValueError(f"unknown template placeholder(s): {', '.join(sorted(set(unknown)))}")
    return rendered


def cmd_render_docker(args: Any) -> int:
    raw_slug = str(getattr(args, "slug", None) or "").strip()
    raw_name = str(getattr(args, "name", None) or "").strip()
    if raw_slug:
        slug = paths.slugify(raw_slug, max_len=None)
    elif raw_name:
        try:
            _, slug = _normalize_display_and_slug(raw_name)
        except ValueError as exc:
            return _emit_error(args.json, "invalid_name", str(exc))
    else:
        return _emit_error(args.json, "missing_target", "pass --slug or --name for render-docker")
    if not SAFE_SLUG_RE.match(slug):
        return _emit_error(args.json, "invalid_slug", f"invalid host slug: {slug!r}")

    base_image = str(getattr(args, "base_image", None) or DEFAULT_BASE_IMAGE).strip()
    if not SAFE_IMAGE_RE.match(base_image):
        return _emit_error(args.json, "invalid_base_image", f"invalid base image reference: {base_image!r}")

    shared_root = getattr(args, "shared_root", None)
    saved_cfg: dict[str, Any] = {}
    try:
        saved_cfg = _read_existing(shared_root)
    except Exception:
        saved_cfg = {}

    raw_pattern = str(
        getattr(args, "compose_dir_pattern", None)
        or saved_cfg.get("compose_dir_pattern")
        or DEFAULT_COMPOSE_DIR_PATTERN
    ).strip()
    try:
        rel_dir, default_compose_path = resolve_compose_paths(slug, raw_pattern)
        compose_dir_pattern = validate_compose_dir_pattern(raw_pattern)
    except ValueError as exc:
        return _emit_error(args.json, "invalid_compose_dir_pattern", str(exc))

    output_raw = str(getattr(args, "output_dir", None) or "").strip()
    repo_raw = str(
        getattr(args, "repo_dir", None)
        or saved_cfg.get("template_repo_path")
        or ""
    ).strip()
    compose_path: str | None = default_compose_path
    if output_raw:
        output_dir = pathlib.Path(output_raw).expanduser()
        compose_path = None
    elif repo_raw:
        repo_dir = pathlib.Path(repo_raw).expanduser()
        if repo_dir.is_symlink() or not repo_dir.is_dir():
            return _emit_error(
                args.json,
                "invalid_repo_dir",
                f"template repository directory does not exist or is a symlink: {repo_dir}",
            )
        output_dir = repo_dir / rel_dir
        if not files.is_within(output_dir, repo_dir):
            return _emit_error(
                args.json,
                "unsafe_output_dir",
                f"resolved output directory escapes repo_dir: {output_dir}",
            )
    else:
        return _ask(
            args.json,
            "template_repo_needed",
            (
                f"where should '{rel_dir}' be rendered? Pass --repo-dir <template-repo-path>, "
                "--output-dir <path>, or set --template-repo-path in setup"
            ),
            {"relative_dir": rel_dir, "compose_path": default_compose_path, "compose_dir_pattern": compose_dir_pattern},
        )
    if output_dir.is_symlink():
        return _emit_error(args.json, "unsafe_output_dir", f"output directory must not be a symlink: {output_dir}")
    if output_dir.exists() and not output_dir.is_dir():
        return _emit_error(args.json, "unsafe_output_dir", f"output path is not a directory: {output_dir}")

    if not DOCKER_TEMPLATES_DIR.is_dir():
        return _emit_error(args.json, "missing_templates", f"docker templates folder is missing: {DOCKER_TEMPLATES_DIR}")

    names = docker_names(slug)
    values = {**names, "base_image": base_image}
    rendered_files: dict[str, str] = {}
    for fname in DOCKER_TEMPLATE_FILES:
        src = DOCKER_TEMPLATES_DIR / fname
        if src.is_symlink() or not src.is_file():
            return _emit_error(args.json, "missing_templates", f"template file is missing or unsafe: {src}")
        dst = output_dir / fname
        if dst.is_symlink():
            return _emit_error(args.json, "unsafe_output_file", f"destination must not be a symlink: {dst}")
        if dst.exists() and not bool(getattr(args, "force", False)):
            return _emit_error(
                args.json,
                "file_exists",
                f"{dst} already exists; pass --force to overwrite",
            )
        try:
            rendered_files[fname] = render_docker_template(src.read_text(encoding="utf-8"), values)
        except (OSError, ValueError) as exc:
            return _emit_error(args.json, "render_failed", str(exc))

    written_paths = [str(output_dir / fname) for fname in DOCKER_TEMPLATE_FILES]
    if bool(getattr(args, "dry_run", False)):
        payload = {
            "ok": True,
            "status": "dry_run",
            "slug": slug,
            "base_image": base_image,
            "compose_dir_pattern": compose_dir_pattern,
            "relative_dir": rel_dir,
            "compose_path": compose_path,
            "names": names,
            "output_dir": str(output_dir),
            "files": written_paths,
        }
        console.emit(
            args.json,
            payload,
            f"dry run: would render {', '.join(DOCKER_TEMPLATE_FILES)} for '{slug}' into {output_dir}",
        )
        return console.EXIT_OK

    output_dir.mkdir(parents=True, exist_ok=True)
    for fname, content in rendered_files.items():
        files.atomic_write_text(output_dir / fname, content)
    payload = {
        "ok": True,
        "status": "rendered",
        "slug": slug,
        "base_image": base_image,
        "compose_dir_pattern": compose_dir_pattern,
        "relative_dir": rel_dir,
        "compose_path": compose_path,
        "names": names,
        "output_dir": str(output_dir),
        "files": written_paths,
    }
    console.emit(
        args.json,
        payload,
        f"rendered {', '.join(DOCKER_TEMPLATE_FILES)} for '{slug}' into {output_dir}",
    )
    return console.EXIT_OK


def cmd_uninstall(args: Any) -> int:
    return uninstall_mod.uninstall(
        SLUG,
        shared_root=getattr(args, "shared_root", None),
        yes=bool(getattr(args, "yes", False) and not getattr(args, "dry_run", False)),
        as_json=bool(getattr(args, "json", False)),
    )


def cmd_selftest(_args: Any) -> int:
    import unittest

    suite = unittest.defaultTestLoader.discover(str(SCRIPTS_DIR), pattern="selftest.py")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return console.EXIT_OK if result.wasSuccessful() else console.EXIT_ERROR


def build_parser() -> console.Parser:
    parser = console.Parser(prog="skill.py", description="Provision and manage OpenBot hosts on Dokploy.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("describe", help=COMMANDS["describe"])
    p.set_defaults(func=cmd_describe)

    p = sub.add_parser("setup", help=COMMANDS["setup"])
    console.add_shared_args(p)
    p.add_argument("--url", help="Dokploy panel address")
    p.add_argument("--api-key-env", help="env/vault key name (default DOKPLOY_API_KEY)")
    p.add_argument("--project", help="Dokploy project holding host apps")
    p.add_argument("--environment", help="environment inside the project")
    p.add_argument("--provider", help="GitHub provider name or id")
    p.add_argument("--service-name", help="compose service name (default openbot)")
    p.add_argument("--container-work-dir", help="absolute work dir inside host container")
    p.add_argument("--template-owner", help="GitHub owner/org of template repository")
    p.add_argument("--template-repository", help="GitHub repository holding compose templates")
    p.add_argument("--template-repo-path", help="optional local checkout path of the template repository")
    p.add_argument(
        "--compose-dir-pattern",
        help=f"relative per-host compose folder pattern containing '{{slug}}' (default {DEFAULT_COMPOSE_DIR_PATTERN})",
    )
    p.add_argument("--branch", help="template repository branch (default main)")
    p.add_argument("--compose-type", help="Dokploy composeType (default docker-compose)")
    p.add_argument("--dry-run", action="store_true", help="preview setup without writing files")
    p.set_defaults(func=cmd_setup)

    for cmd_name in ("status", "verify"):
        p = sub.add_parser(cmd_name, help=COMMANDS[cmd_name])
        console.add_shared_args(p)
        p.add_argument("--name")
        p.add_argument("--slug")
        p.add_argument("--compose-id")
        p.set_defaults(func=cmd_status if cmd_name == "status" else cmd_verify)

    p = sub.add_parser("gate", help=COMMANDS["gate"])
    console.add_shared_args(p)
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="report the decision without updating state")
    p.set_defaults(func=cmd_gate)

    p = sub.add_parser("render-docker", help=COMMANDS["render-docker"])
    console.add_shared_args(p)
    p.add_argument("--slug", help="host slug (letters, digits, hyphens)")
    p.add_argument("--name", help="display name folded into a slug when --slug is omitted")
    p.add_argument("--repo-dir", help="local template repo root (defaults to configured template_repo_path)")
    p.add_argument("--compose-dir-pattern", help=f"override pattern (default {DEFAULT_COMPOSE_DIR_PATTERN})")
    p.add_argument("--output-dir", help="explicit destination folder override for docker-compose.yml and Dockerfile")
    p.add_argument("--base-image", default=DEFAULT_BASE_IMAGE, help="base OpenBot container image")
    p.add_argument("--force", action="store_true", help="overwrite existing rendered files")
    p.add_argument("--dry-run", action="store_true", help="preview rendered targets without writing files")
    p.set_defaults(func=cmd_render_docker)

    p = sub.add_parser("create", help=COMMANDS["create"])
    console.add_shared_args(p)
    p.add_argument("--name", required=True, help="display name, free text")
    p.add_argument("--slug", help="app slug, default from display name")
    p.add_argument("--server-name", help="account hostname, default from display name")
    p.add_argument("--project", help="override Dokploy project")
    p.add_argument("--environment", help="override environment")
    p.add_argument("--provider", help="override GitHub provider")
    p.add_argument("--owner", help="override template owner")
    p.add_argument("--repository", help="override template repository")
    p.add_argument("--branch", help="override template branch")
    p.add_argument("--compose-path", help="compose file path inside template repo (defaults from compose_dir_pattern)")
    p.add_argument("--deploy", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--wait", type=float, default=20.0, help="minutes to wait for deploy")
    p.add_argument("--poll-interval", type=float, default=10.0, help=argparse.SUPPRESS)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("register", help=COMMANDS["register"])
    console.add_shared_args(p)
    p.add_argument("--name")
    p.add_argument("--slug")
    p.add_argument("--compose-id")
    p.add_argument("--server-name")
    p.add_argument("--service-name")
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--claim-stdin", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("host-status", help=COMMANDS["host-status"])
    console.add_shared_args(p)
    p.add_argument("--name")
    p.add_argument("--slug")
    p.add_argument("--compose-id")
    p.add_argument("--service-name")
    p.add_argument("--timeout", type=float, default=120.0)
    p.set_defaults(func=cmd_host_status)

    p = sub.add_parser("rename", help=COMMANDS["rename"])
    console.add_shared_args(p)
    p.add_argument("--name", required=True, help="new display name")
    p.add_argument("--slug")
    p.add_argument("--compose-id")
    p.add_argument("--service-name")
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_rename)

    p = sub.add_parser("delete", help=COMMANDS["delete"])
    console.add_shared_args(p)
    p.add_argument("--name")
    p.add_argument("--slug")
    p.add_argument("--compose-id")
    p.add_argument("--delete-volumes", action="store_true")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--poll-interval", type=float, default=2.0, help=argparse.SUPPRESS)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("uninstall", help=COMMANDS["uninstall"])
    console.add_shared_args(p)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true")
    mode.add_argument("--dry-run", action="store_true", help="list files only (default)")
    p.set_defaults(func=cmd_uninstall)

    p = sub.add_parser("selftest", help=COMMANDS["selftest"])
    p.set_defaults(func=cmd_selftest)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    raw = list(argv) if argv is not None else sys.argv[1:]
    parser = build_parser()
    args = parser.parse_args(raw)
    return audit.run_audited(SLUG, args, raw)


if __name__ == "__main__":
    raise SystemExit(main())
