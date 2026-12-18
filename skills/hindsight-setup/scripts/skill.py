#!/usr/bin/env python3
"""Single entry point for the hindsight-setup skill.

Common commands: describe, setup, status, gate, verify, uninstall, selftest.
Capability commands: probe, banks, create-bank, import-template.

This is an operator skill. It probes and asks for the Hindsight base URL rather
than assuming Docker or a fixed network path; any http(s) address reachable
from the target host works, including single-label service names.

Exit codes: 0 ok or ready, 1 error or failed check, 2 setup or answer needed,
3 verification mismatch.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
from typing import Any, Sequence

HERE = pathlib.Path(__file__).resolve()
SCRIPTS_DIR = HERE.parent
SKILL_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from skillkit_bootstrap import SkillkitUnavailable, load_skillkit  # noqa: E402

REQUIRED_SKILLKIT_API = 1
try:
    _SKILLKIT = load_skillkit(HERE, sys.argv[1:], required_api=REQUIRED_SKILLKIT_API)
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
    config as skill_config,
    console,
    env,
    gates,
    net,
    paths,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations.hindsight import (  # noqa: E402
    DEFAULT_API_KEY_ENV,
    DEFAULT_URL,
    EXPECTED_MCP_TOOLS,
    Api,
    normalise_endpoint,
    optional_api_key,
    require_bank_id,
)

SLUG = "hindsight-setup"
VERSION = "1.0.0"
SUMMARY = (
    "Onboard an OpenBot host and selected agents to Hindsight: find a reachable "
    "Hindsight endpoint, verify health and banks, register the host MCP server, "
    "create missing banks and import the teammate template, install the memory "
    "skill and AGENTS.md bank line, and verify recall end to end."
)
DEFAULTS: dict[str, str] = {
    "hindsight_url": DEFAULT_URL,
    "api_key_env": DEFAULT_API_KEY_ENV,
}
COMMANDS = {
    "describe": "print this skill signature as JSON",
    "setup": "ask for or validate the Hindsight base URL, probe it, and save host config",
    "status": "read-only health and bank list check against the configured endpoint",
    "gate": "deterministic wake decision: missing config, ambiguous key or changed config",
    "probe": "check a Hindsight base URL: /health and GET /v1/default/banks",
    "banks": "list existing Hindsight banks without changing them",
    "create-bank": "create one missing bank (never modifies an existing bank); supports --dry-run",
    "import-template": "preview or apply the teammate template to one bank; supports --dry-run",
    "verify": "re-check config, Hindsight health and bank access",
    "uninstall": "list then remove only this skill's managed data folder",
    "selftest": "run the offline end-to-end test suite",
}


def build_describe() -> dict[str, Any]:
    return {
        "name": SLUG,
        "version": VERSION,
        "summary": SUMMARY,
        "kind": "operator",
        "requires_config": True,
        "secret": {
            "config_key": "api_key_env",
            "default": DEFAULT_API_KEY_ENV,
            "required": False,
            "stored_in": "OpenBot vault or process environment",
            "note": "needed only when the Hindsight endpoint requires API auth",
        },
        "config_keys": list(DEFAULTS),
        "expected_mcp_tools": list(EXPECTED_MCP_TOOLS),
        "references": [
            "references/host-checklist.md",
            "references/openbot-teammate-template.json",
        ],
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


def cmd_describe(_args: Any) -> int:
    console.print_json(build_describe())
    return console.EXIT_OK


def _payload(as_json: bool, payload: dict[str, Any], code: int, line: str) -> int:
    console.emit(as_json, payload, line)
    return code


def _invalid(args: Any, field: str, error: str) -> int:
    payload = {"ok": False, "status": "invalid_value", "field": field, "error": error}
    return _payload(args.json, payload, console.EXIT_ERROR, f"invalid {field}: {error}")


def _shared_root_ask(args: Any, action: str, exc: Exception) -> int:
    ask = (
        f"where is this host's Shared folder? ({exc}). "
        f"Run: python3 scripts/skill.py {action} --shared-root <Shared path>"
    )
    payload = {"ok": False, "status": "shared_root_needed", "ask": ask, "error": str(exc)}
    return _payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}")


def _read_existing(shared_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    path = paths.config_path(SLUG, shared_root)
    if not path.is_file():
        return {}
    try:
        return skill_config.read_raw(SLUG, shared_root)
    except skill_config.ConfigMissing as exc:
        raise RuntimeError(f"config exists but is unusable: {exc}") from None


def _merge(values: dict[str, Any] | None) -> dict[str, Any]:
    result = dict(DEFAULTS)
    for key, value in (values or {}).items():
        if value not in (None, ""):
            result[key] = value
    return result


def _load_config(
    shared_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    path = paths.config_path(SLUG, shared_root)
    if not path.is_file():
        raise RuntimeError(
            f"config not found at {path}; run python3 scripts/skill.py setup --url <Hindsight base URL>"
        )
    try:
        raw = skill_config.read_raw(SLUG, shared_root)
    except skill_config.ConfigMissing as exc:
        raise RuntimeError(str(exc)) from None
    values = _merge(raw)
    if not normalise_endpoint(values.get("hindsight_url")):
        raise RuntimeError("hindsight_url is empty or not an http(s) base URL")
    if not env.is_valid_env_name(values.get("api_key_env")):
        raise RuntimeError(
            "api_key_env is not a valid environment or vault key name"
        )
    return values


def _effective(values: dict[str, Any]) -> dict[str, str]:
    out = dict(values)
    override = os.environ.get("HINDSIGHT_BASE_URL") or os.environ.get("HINDSIGHT_URL")
    if override and normalise_endpoint(override):
        out["hindsight_url"] = normalise_endpoint(override)
    return out


def _api_for(values: dict[str, Any]) -> tuple[Api, dict[str, Any]]:
    key_name = str(values.get("api_key_env") or DEFAULT_API_KEY_ENV)
    token, key_status = optional_api_key(key_name)
    return Api(str(values["hindsight_url"]), token=token), key_status


def _url_ask(url: str, error: str, key_name: str, *, key_status: dict[str, Any] | None = None) -> dict[str, Any]:
    ask = (
        f"what is the Hindsight base URL reachable from this host? ({error}). "
        "Ask the owner for the address; it can be an internal service name, a local "
        "port or an HTTPS endpoint (with API auth if needed). "
        "Run: python3 scripts/skill.py setup --url <Hindsight base URL>"
    )
    return {
        "ok": False,
        "status": "url_needed",
        "hindsight_url": url,
        "probe_error": error,
        "api_key_env": key_name,
        "api_key": key_status or {},
        "ask": ask,
        "next": [ask],
    }


def _network_error_payload(
    args: Any, exc: Exception, url: str, key_status: dict[str, Any], key_name: str, *, setup: bool
) -> int:
    if isinstance(exc, net.HttpError) and exc.status in (401, 403):
        if not key_status.get("present"):
            ask = (
                f"Hindsight at {url} requires API auth; save {key_name} in the "
                "OpenBot vault or set it in this command's environment "
                "(use openbot.list_api_keys / openbot.request_api_key)"
            )
            payload = {
                "ok": False,
                "status": "api_key_needed",
                "hindsight_url": url,
                "api_key": key_status,
                "probe_error": str(exc),
                "ask": ask,
                "next": [ask],
            }
            return _payload(
                args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}"
            )
        payload = {
            "ok": False,
            "status": "auth_failed",
            "hindsight_url": url,
            "api_key": key_status,
            "error": str(exc),
            "next": [
                "replace the vault key once through openbot.request_api_key; do not loop"
            ],
        }
        return _payload(args.json, payload, console.EXIT_ERROR, f"auth failed: {exc}")
    if setup:
        payload = _url_ask(url, str(exc), key_name, key_status=key_status)
        return _payload(
            args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {payload['ask']}"
        )
    payload = {
        "ok": False,
        "status": "hindsight_unavailable",
        "hindsight_url": url,
        "api_key": key_status,
        "problems": [str(exc)],
        "next": [
            "ask the owner for a Hindsight base URL reachable from this host, "
            "then run: python3 scripts/skill.py setup --url <Hindsight base URL>"
        ],
    }
    return _payload(
        args.json, payload, console.EXIT_ERROR, f"Hindsight unavailable: {exc}"
    )


def cmd_setup(args: Any) -> int:
    try:
        paths.config_home(args.shared_root)
    except paths.PathError as exc:
        return _shared_root_ask(args, "setup", exc)
    try:
        existing = _read_existing(args.shared_root)
    except RuntimeError as exc:
        payload = {"ok": False, "status": "config_unusable", "error": str(exc)}
        return _payload(args.json, payload, console.EXIT_ERROR, f"error: {exc}")
    values = _merge(existing)

    if args.api_key_env is not None:
        if not env.is_valid_env_name(args.api_key_env):
            return _invalid(
                args,
                "api_key_env",
                "use letters, digits and underscore, starting with a letter or underscore",
            )
        values["api_key_env"] = args.api_key_env
    if not env.is_valid_env_name(values.get("api_key_env")):
        return _invalid(
            args,
            "api_key_env",
            "use letters, digits and underscore, starting with a letter or underscore",
        )

    explicit = (
        args.url
        or os.environ.get("HINDSIGHT_BASE_URL")
        or os.environ.get("HINDSIGHT_URL")
    )
    candidate = explicit or str(values.get("hindsight_url") or DEFAULT_URL)
    url = normalise_endpoint(candidate)
    if not url:
        return _invalid(args, "hindsight_url", f"not an http(s) base URL: {candidate!r}")
    values["hindsight_url"] = url
    key_name = values["api_key_env"]

    try:
        api, key_status = _api_for(values)
    except env.KeyMissing as exc:
        ask = str(exc)
        payload = {
            "ok": False,
            "status": "api_key_needed",
            "api_key": exc.status,
            "ask": ask,
            "next": [ask],
        }
        return _payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}")

    try:
        api.health(timeout=3)
        banks = api.bank_ids(timeout=8)
    except (net.NetError, ValueError) as exc:
        return _network_error_payload(
            args, exc, url, key_status, key_name, setup=True
        )

    dry_run = bool(getattr(args, "dry_run", False))
    if dry_run:
        saved = paths.config_path(SLUG, args.shared_root)
        manifest = paths.manifest_path(SLUG, args.shared_root)
        would_write: list[str] = []
        if not saved.is_file() or existing != values:
            would_write.append(str(saved))
        if not manifest.is_file() or would_write:
            would_write.append(str(manifest))
        payload = {
            "ok": True,
            "dry_run": True,
            "status": "configured",
            "would_write": would_write,
            "config": str(saved),
            "hindsight_url": url,
            "api_key": key_status,
            "banks": banks,
            "bank_count": len(banks),
            "next": "follow SKILL.md and references/host-checklist.md; create only missing banks",
        }
        line = (
            f"dry-run: would configure {saved}\n"
            f"hindsight: {url} ({len(banks)} banks: {', '.join(banks) or '-'})\n"
            "next: follow SKILL.md and references/host-checklist.md; create only missing banks"
        )
        return _payload(args.json, payload, console.EXIT_OK, line)

    saved = skill_config.save(SLUG, values, args.shared_root)
    skill_config.write_manifest(
        SLUG,
        owned=("config.json", "state", "temp"),
        routine_patterns=(SLUG,),
        shared_root=args.shared_root,
    )
    payload = {
        "ok": True,
        "status": "configured",
        "config": str(saved),
        "hindsight_url": url,
        "api_key": key_status,
        "banks": banks,
        "bank_count": len(banks),
        "next": "follow SKILL.md and references/host-checklist.md; create only missing banks",
    }
    line = (
        f"configured {saved}\n"
        f"hindsight: {url} ({len(banks)} banks: {', '.join(banks) or '-'})\n"
        "next: follow SKILL.md and references/host-checklist.md; create only missing banks"
    )
    return _payload(args.json, payload, console.EXIT_OK, line)


def _ready_status(
    args: Any, action: str, *, verify: bool = False
) -> tuple[dict[str, Any] | None, int]:
    def failure(status: str, problems: list[str], next_steps: list[str], code: int) -> tuple[None, int]:
        if verify:
            payload = {
                "ok": False,
                "status": "not_verified",
                "problems": problems,
                "next": next_steps,
            }
            return None, _payload(
                args.json,
                payload,
                console.EXIT_DIFF,
                "not verified: " + "; ".join(problems),
            )
        payload = {
            "ok": False,
            "status": status,
            "problems": problems,
            "next": next_steps,
        }
        return None, _payload(args.json, payload, code, f"{status}: " + "; ".join(problems))

    try:
        cfg = _load_config(args.shared_root)
    except paths.PathError as exc:
        if verify:
            return failure("shared_root_needed", [str(exc)], [
                f"pass --shared-root <Shared path> or run: python3 scripts/skill.py {action} --shared-root <Shared path>"
            ], console.EXIT_DIFF)
        return None, _shared_root_ask(args, action, exc)
    except RuntimeError as exc:
        return failure(
            "setup_required",
            [str(exc)],
            ["run: python3 scripts/skill.py setup --url <Hindsight base URL>"],
            console.EXIT_NEEDS_INPUT,
        )

    effective = _effective(cfg)
    key_name = str(effective.get("api_key_env") or DEFAULT_API_KEY_ENV)
    try:
        api, key_status = _api_for(effective)
    except env.KeyMissing as exc:
        return failure(
            "api_key_needed",
            [str(exc)],
            ["save the key in the OpenBot vault or set it in this environment"],
            console.EXIT_NEEDS_INPUT,
        )
    try:
        api.health(timeout=3)
        banks = api.bank_ids(timeout=8)
    except net.HttpError as exc:
        if exc.status in (401, 403) and not key_status.get("present"):
            return failure(
                "api_key_needed",
                [str(exc)],
                [
                    f"Hindsight requires API auth; save {key_name} in the OpenBot vault or environment"
                ],
                console.EXIT_NEEDS_INPUT,
            )
        return failure(
            "auth_failed" if exc.status in (401, 403) else "hindsight_error",
            [str(exc)],
            ["replace the vault key once if auth failed; otherwise check the endpoint and Hindsight health"],
            console.EXIT_ERROR if not verify else console.EXIT_DIFF,
        )
    except (net.NetError, ValueError) as exc:
        return failure(
            "hindsight_unavailable",
            [str(exc)],
            [
                "ask the owner for a Hindsight base URL reachable from this host, "
                "then run: python3 scripts/skill.py setup --url <Hindsight base URL>"
            ],
            console.EXIT_ERROR if not verify else console.EXIT_DIFF,
        )

    payload = {
        "ok": True,
        "status": "verified" if verify else "ready",
        "hindsight_url": effective["hindsight_url"],
        "api_key": key_status,
        "banks": banks,
        "bank_count": len(banks),
    }
    return payload, console.EXIT_OK


def cmd_status(args: Any) -> int:
    payload, code = _ready_status(args, "status", verify=False)
    if payload is None:
        return code
    line = f"ready: {payload['hindsight_url']} ({payload['bank_count']} banks)"
    return _payload(args.json, payload, console.EXIT_OK, line)


def cmd_verify(args: Any) -> int:
    payload, code = _ready_status(args, "verify", verify=True)
    if payload is None:
        return code
    line = f"verified: {payload['hindsight_url']} ({payload['bank_count']} banks)"
    return _payload(args.json, payload, console.EXIT_OK, line)


def cmd_gate(args: Any) -> int:
    try:
        cfg = _load_config(args.shared_root)
    except paths.PathError:
        print(json.dumps({"wakeAgent": True, "reason": "shared_root_needed"}, ensure_ascii=True))
        return console.EXIT_OK
    except RuntimeError:
        gates.run_gate(
            SLUG,
            "gate",
            fingerprint_value=gates.fingerprint({"skill": SLUG, "config": "missing"}),
            blockers=["setup_required"],
            force=args.force,
            read_only=args.dry_run,
            shared_root=args.shared_root,
        )
        return console.EXIT_OK
    effective = _effective(cfg)
    key_name = str(effective.get("api_key_env") or DEFAULT_API_KEY_ENV)
    key_status = env.api_key_status(key_name)
    blockers: list[str] = []
    if key_status.get("source") == "ambiguous":
        blockers.append("api_key_ambiguous")
    elif key_status.get("source") == "invalid_name":
        blockers.append("api_key_invalid")
    fp_payload: dict[str, Any] = {
        "skill": SLUG,
        "hindsight_url": effective["hindsight_url"],
        "api_key_env": key_name,
        "key_present": bool(key_status.get("present")),
        "key_source": key_status.get("source"),
    }
    if key_status.get("path"):
        try:
            info = pathlib.Path(str(key_status["path"])).stat()
            fp_payload["key_file"] = {"mtime_ns": info.st_mtime_ns, "size": info.st_size}
        except OSError:
            fp_payload["key_file"] = "unreadable"
    gates.run_gate(
        SLUG,
        "gate",
        fingerprint_value=gates.fingerprint(fp_payload),
        blockers=blockers,
        force=args.force,
        read_only=args.dry_run,
        shared_root=args.shared_root,
        detail={
            "hindsight_url": effective["hindsight_url"],
            "api_key_env": key_name,
        },
    )
    return console.EXIT_OK


def _api_or_error(
    args: Any, action: str
) -> tuple[tuple[Api, dict[str, Any], dict[str, str]] | None, int]:
    try:
        cfg = _load_config(args.shared_root)
    except paths.PathError as exc:
        return None, _shared_root_ask(args, action, exc)
    except RuntimeError as exc:
        payload = {
            "ok": False,
            "status": "setup_required",
            "problems": [str(exc)],
            "next": ["run: python3 scripts/skill.py setup --url <Hindsight base URL>"],
        }
        return None, _payload(
            args.json, payload, console.EXIT_NEEDS_INPUT, f"setup required: {exc}"
        )
    effective = _effective(cfg)
    key_name = str(effective.get("api_key_env") or DEFAULT_API_KEY_ENV)
    try:
        api, key_status = _api_for(effective)
    except env.KeyMissing as exc:
        payload = {
            "ok": False,
            "status": "api_key_needed",
            "api_key": exc.status,
            "problems": [str(exc)],
            "next": ["save the key in the OpenBot vault or set it in this environment"],
        }
        return None, _payload(
            args.json, payload, console.EXIT_NEEDS_INPUT, f"error: {exc}"
        )
    return (api, key_status, effective), 0


def _write_error(
    args: Any, exc: Exception, key_status: dict[str, Any], key_name: str
) -> int:
    if isinstance(exc, net.HttpError) and exc.status in (401, 403):
        if not key_status.get("present"):
            ask = (
                f"Hindsight requires API auth; save {key_name} in the OpenBot vault "
                "or set it in this environment (use openbot.list_api_keys / openbot.request_api_key)"
            )
            payload = {
                "ok": False,
                "status": "api_key_needed",
                "api_key": key_status,
                "problems": [str(exc)],
                "ask": ask,
                "next": [ask],
            }
            return _payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}")
        payload = {
            "ok": False,
            "status": "auth_failed",
            "api_key": key_status,
            "problems": [str(exc)],
            "next": ["replace the vault key once through openbot.request_api_key; do not loop"],
        }
        return _payload(args.json, payload, console.EXIT_ERROR, f"auth failed: {exc}")
    payload = {
        "ok": False,
        "status": "hindsight_error",
        "problems": [str(exc)],
        "next": ["check Hindsight reachability and the saved hindsight_url"],
    }
    return _payload(args.json, payload, console.EXIT_ERROR, f"error: {exc}")


def cmd_probe(args: Any) -> int:
    url_override = args.url
    if url_override is not None:
        url = normalise_endpoint(url_override)
        if not url:
            return _invalid(
                args, "hindsight_url", f"not an http(s) base URL: {url_override!r}"
            )
        key_name = args.api_key_env
        if not key_name:
            try:
                existing = _read_existing(args.shared_root)
                key_name = existing.get("api_key_env")
            except (RuntimeError, paths.PathError):
                key_name = None
        key_name = key_name or DEFAULT_API_KEY_ENV
        if not env.is_valid_env_name(key_name):
            return _invalid(
                args,
                "api_key_env",
                "use letters, digits and underscore, starting with a letter or underscore",
            )
        values = {"hindsight_url": url, "api_key_env": key_name}
    else:
        try:
            cfg = _load_config(args.shared_root)
        except paths.PathError as exc:
            return _shared_root_ask(args, "probe", exc)
        except RuntimeError as exc:
            payload = {
                "ok": False,
                "status": "setup_required",
                "problems": [str(exc)],
                "next": [
                    "pass --url <Hindsight base URL> or run: python3 scripts/skill.py setup --url <Hindsight base URL>"
                ],
            }
            return _payload(
                args.json, payload, console.EXIT_NEEDS_INPUT, f"setup required: {exc}"
            )
        values = _effective(cfg)
        if args.api_key_env:
            if not env.is_valid_env_name(args.api_key_env):
                return _invalid(
                    args,
                    "api_key_env",
                    "use letters, digits and underscore, starting with a letter or underscore",
                )
            values["api_key_env"] = args.api_key_env
    url = str(values["hindsight_url"])
    key_name = str(values.get("api_key_env") or DEFAULT_API_KEY_ENV)
    try:
        api, key_status = _api_for(values)
    except env.KeyMissing as exc:
        payload = {
            "ok": False,
            "status": "api_key_needed",
            "hindsight_url": url,
            "api_key": exc.status,
            "ask": str(exc),
            "next": [str(exc)],
        }
        return _payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {exc}")
    try:
        health = api.health(timeout=3)
        banks = api.bank_ids(timeout=8)
    except (net.NetError, ValueError) as exc:
        return _network_error_payload(
            args, exc, url, key_status, key_name, setup=False
        )
    payload = {
        "ok": True,
        "status": "healthy",
        "hindsight_url": url,
        "api_key": key_status,
        "health": health,
        "banks": banks,
        "bank_count": len(banks),
    }
    line = f"healthy: {url} ({len(banks)} banks: {', '.join(banks) or '-'})"
    return _payload(args.json, payload, console.EXIT_OK, line)


def cmd_banks(args: Any) -> int:
    resolved, code = _api_or_error(args, "banks")
    if resolved is None:
        return code
    api, key_status, effective = resolved
    try:
        banks = api.list_banks(timeout=8)
    except (net.NetError, ValueError) as exc:
        return _write_error(args, exc, key_status, effective["api_key_env"])
    payload = {
        "ok": True,
        "status": "listed",
        "hindsight_url": effective["hindsight_url"],
        "banks": banks,
        "bank_ids": [str(item["bank_id"]) for item in banks],
        "bank_count": len(banks),
    }
    if args.json:
        console.print_json(payload)
    else:
        if banks:
            for item in banks:
                name = item.get("name") or ""
                print(f"bank: {item['bank_id']}" + (f" ({name})" if name else ""))
        else:
            print("banks: none")
    return console.EXIT_OK


def _validated_bank_id(args: Any, raw: str) -> tuple[str | None, int]:
    try:
        return require_bank_id(raw), console.EXIT_OK
    except ValueError as exc:
        return None, _invalid(args, "bank_id", str(exc))


def cmd_create_bank(args: Any) -> int:
    bank_id, code = _validated_bank_id(args, args.bank_id)
    if bank_id is None:
        return code
    name = (args.name or bank_id).strip()
    if not name:
        return _invalid(args, "name", "bank name is empty")
    resolved, code = _api_or_error(args, "create-bank")
    if resolved is None:
        return code
    api, key_status, effective = resolved
    try:
        existing = api.bank_ids(timeout=8)
    except (net.NetError, ValueError) as exc:
        return _write_error(args, exc, key_status, effective["api_key_env"])
    if bank_id in existing:
        payload = {
            "ok": True,
            "status": "exists",
            "bank_id": bank_id,
            "name": name,
            "created": False,
            "changed": False,
            "hindsight_url": effective["hindsight_url"],
            "bank_ids": existing,
        }
        return _payload(
            args.json,
            payload,
            console.EXIT_OK,
            f"exists: {bank_id} (left unchanged)",
        )
    if args.dry_run:
        payload = {
            "ok": True,
            "dry_run": True,
            "status": "dry_run",
            "bank_id": bank_id,
            "name": name,
            "created": False,
            "would_create": True,
            "hindsight_url": effective["hindsight_url"],
            "bank_ids": existing,
        }
        return _payload(
            args.json,
            payload,
            console.EXIT_OK,
            f"dry run: would create bank {bank_id} ({name})",
        )
    try:
        response = api.create_bank(bank_id, name)
    except (net.NetError, ValueError) as exc:
        return _write_error(args, exc, key_status, effective["api_key_env"])
    payload = {
        "ok": True,
        "status": "created",
        "bank_id": bank_id,
        "name": name,
        "created": True,
        "changed": True,
        "hindsight_url": effective["hindsight_url"],
        "response": response,
    }
    return _payload(args.json, payload, console.EXIT_OK, f"created: {bank_id}")

def cmd_import_template(args: Any) -> int:
    bank_id, code = _validated_bank_id(args, args.bank_id)
    if bank_id is None:
        return code
    template_path = (
        pathlib.Path(os.path.expanduser(args.file))
        if args.file
        else SKILL_ROOT / "references" / "openbot-teammate-template.json"
    )
    try:
        manifest = json.loads(template_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        payload = {
            "ok": False,
            "status": "invalid_template",
            "template": str(template_path),
            "error": f"template file could not be read as JSON: {exc}",
        }
        return _payload(
            args.json, payload, console.EXIT_ERROR, f"error: {payload['error']}"
        )
    if not isinstance(manifest, dict) or not manifest:
        payload = {
            "ok": False,
            "status": "invalid_template",
            "template": str(template_path),
            "error": "template manifest must be a non-empty JSON object",
        }
        return _payload(
            args.json, payload, console.EXIT_ERROR, f"error: {payload['error']}"
        )
    resolved, code = _api_or_error(args, "import-template")
    if resolved is None:
        return code
    api, key_status, effective = resolved
    try:
        existing = api.bank_ids(timeout=8)
    except (net.NetError, ValueError) as exc:
        return _write_error(args, exc, key_status, effective["api_key_env"])
    if bank_id not in existing:
        payload = {
            "ok": False,
            "status": "bank_missing",
            "bank_id": bank_id,
            "hindsight_url": effective["hindsight_url"],
            "bank_ids": existing,
            "error": f"bank {bank_id!r} does not exist; create it first",
            "next": [f'run: python3 scripts/skill.py create-bank {bank_id} --name "<Agent name> @ <host>"'],
        }
        return _payload(
            args.json,
            payload,
            console.EXIT_ERROR,
            f"error: bank {bank_id!r} does not exist; create it first",
        )
    try:
        response = api.import_template(
            bank_id, manifest, dry_run=bool(args.dry_run)
        )
    except (net.NetError, ValueError) as exc:
        return _write_error(args, exc, key_status, effective["api_key_env"])
    dry_run = bool(args.dry_run)
    payload = {
        "ok": True,
        "status": "dry_run" if dry_run else "imported",
        "bank_id": bank_id,
        "template": str(template_path),
        "dry_run": dry_run,
        "applied": not dry_run,
        "hindsight_url": effective["hindsight_url"],
        "response": response,
    }
    if dry_run:
        line = f"dry run: would import template {template_path.name} into {bank_id}"
    else:
        line = f"imported template {template_path.name} into {bank_id}"
    return _payload(args.json, payload, console.EXIT_OK, line)


def cmd_uninstall(args: Any) -> int:
    return uninstall_mod.uninstall(
        SLUG,
        shared_root=args.shared_root,
        yes=bool(args.yes and not args.dry_run),
        as_json=args.json,
    )


def cmd_selftest(_args: Any) -> int:
    scripts_dir = str(HERE.parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import selftest  # noqa: PLC0415

    return console.EXIT_OK if selftest.run(verbosity=2) else console.EXIT_ERROR


def _add_shared(child: console.Parser, *, json_flag: bool = True) -> None:
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    if json_flag:
        child.add_argument("--json", action="store_true")


def build_parser() -> console.Parser:
    parser = console.Parser(prog="skill.py", description="Hindsight setup skill")
    sub = parser.add_subparsers(dest="command", required=True)

    child = sub.add_parser("describe", help=COMMANDS["describe"])
    child.set_defaults(func=cmd_describe)

    child = sub.add_parser("setup", help=COMMANDS["setup"])
    child.add_argument("--url", help="Hindsight base URL reachable from this host")
    child.add_argument(
        "--api-key-env",
        help="environment or vault key name for optional Hindsight API auth",
    )
    child.add_argument("--dry-run", action="store_true", help="preview setup without writing files")
    _add_shared(child)
    child.set_defaults(func=cmd_setup)

    child = sub.add_parser("status", help=COMMANDS["status"])
    _add_shared(child)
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

    child = sub.add_parser("probe", help=COMMANDS["probe"])
    child.add_argument("--url", help="candidate Hindsight base URL to probe without saving")
    child.add_argument(
        "--api-key-env",
        help="environment or vault key name for optional Hindsight API auth",
    )
    _add_shared(child)
    child.set_defaults(func=cmd_probe)

    child = sub.add_parser("banks", help=COMMANDS["banks"])
    _add_shared(child)
    child.set_defaults(func=cmd_banks)

    child = sub.add_parser("create-bank", help=COMMANDS["create-bank"])
    child.add_argument("bank_id", help="bank id, for example agent@host or fleet")
    child.add_argument("--name", help="display name for a new bank; defaults to bank id")
    child.add_argument("--dry-run", action="store_true", help="print the plan without creating")
    _add_shared(child)
    child.set_defaults(func=cmd_create_bank)

    child = sub.add_parser("import-template", help=COMMANDS["import-template"])
    child.add_argument("bank_id", help="existing bank id to receive the template")
    child.add_argument("--file", help="template JSON path; defaults to the bundled teammate template")
    child.add_argument("--dry-run", action="store_true", help="preview import without applying")
    _add_shared(child)
    child.set_defaults(func=cmd_import_template)

    child = sub.add_parser("verify", help=COMMANDS["verify"])
    _add_shared(child)
    child.set_defaults(func=cmd_verify)

    child = sub.add_parser("uninstall", help=COMMANDS["uninstall"])
    mode = child.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true", help="delete the managed data folder")
    mode.add_argument("--dry-run", action="store_true", help="list files only (default)")
    _add_shared(child)
    child.set_defaults(func=cmd_uninstall)

    child = sub.add_parser("selftest", help=COMMANDS["selftest"])
    child.set_defaults(func=cmd_selftest)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(None if argv is None else list(argv))
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
