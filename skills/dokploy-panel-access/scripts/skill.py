#!/usr/bin/env python3
"""Single entry point for the dokploy-panel-access skill.

Common commands: describe, setup, status, gate, verify, uninstall, selftest.
Capability commands: get (read-only), post (write; supports --dry-run).

Exit codes: 0 ok, 1 error, 2 setup or answer needed, 3 verification mismatch.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
from typing import Any, Sequence

HERE = pathlib.Path(__file__).resolve()
SCRIPTS_DIR = HERE.parent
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
    setup as setup_mod,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations.dokploy import Api, valid_endpoint  # noqa: E402

SLUG = "dokploy-panel-access"
VERSION = "2.0.0"
DEFAULTS = {"panel_url": "", "api_key_env": "DOKPLOY_API_KEY"}
PROMPTS = {
    "panel_url": "the Dokploy panel address, for example https://dokploy.example.com",
    "api_key_env": (
        "the environment or vault name that holds the panel API key "
        "(default DOKPLOY_API_KEY)"
    ),
}
COMMANDS = {
    "describe": "print this skill signature as JSON",
    "setup": "save panel_url and api_key_env; report key availability explicitly",
    "status": "read-only readiness check with a live project.all call",
    "gate": "deterministic wake decision: missing config/key or changed fingerprint",
    "get": "GET an endpoint: get ENDPOINT [--param key=value ...]",
    "post": "POST an endpoint: post ENDPOINT (--json JSON | --json-file PATH) [--dry-run]",
    "verify": "re-read project.all to confirm config and key work",
    "uninstall": "list then remove only this skill's managed data folder",
    "selftest": "run the offline end-to-end test suite",
}


def build_describe() -> dict[str, Any]:
    return {
        "name": SLUG,
        "version": VERSION,
        "summary": "Call the Dokploy panel API with a saved address and vault key.",
        "requires_config": True,
        "secret": {
            "config_key": "api_key_env",
            "default": "DOKPLOY_API_KEY",
            "stored_in": "OpenBot vault or process environment",
        },
        "config_keys": ["panel_url", "api_key_env"],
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


def _status_payload(
    as_json: bool,
    payload: dict[str, Any],
    code: int,
    human_line: str | None = None,
) -> int:
    if as_json:
        console.print_json(payload)
    elif human_line:
        print(human_line)
    elif payload.get("ok"):
        print(f"ready: {payload.get('panel_url', '')}")
    else:
        print(f"{payload.get('status', 'error')}: " + "; ".join(payload.get("problems") or []))
        for step in payload.get("next") or []:
            print(f"next: {step}")
    return code


def load_config(shared_root: str | None = None) -> dict[str, Any]:
    data = skill_config.load(SLUG, DEFAULTS, shared_root=shared_root)
    env_url = os.environ.get("DOKPLOY_URL", "").strip()
    if env_url:
        normalised_env = net.normalise_url(env_url)
        if not normalised_env:
            raise skill_config.ConfigMissing("DOKPLOY_URL is not a valid panel address")
        data["panel_url"] = normalised_env
        data["panel_url_source"] = "DOKPLOY_URL"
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
    return data


def _api_from_config(cfg: dict[str, Any]) -> tuple[Api, str]:
    key, source = env.resolve_api_key(cfg["api_key_env"])
    return Api(cfg["panel_url"], key), source


def cmd_describe(_args: Any) -> int:
    console.print_json(build_describe())
    return console.EXIT_OK


def _validate_field(key: str, value: Any) -> str | None:
    if key == "panel_url":
        if not net.normalise_url(value):
            return f"not a panel address: {value!r}"
    elif key == "api_key_env":
        if not env.is_valid_env_name(value):
            return "use letters, digits and underscore, starting with a letter or underscore"
    return None


def cmd_setup(args: Any) -> int:
    provided: dict[str, Any] = {}
    if args.url is not None:
        normalised = net.normalise_url(args.url)
        if not normalised:
            payload = {
                "status": "invalid_value",
                "field": "panel_url",
                "error": f"not a panel address: {args.url!r}",
            }
            console.emit(args.json, payload, f"invalid panel_url: {payload['error']}")
            return console.EXIT_ERROR
        provided["panel_url"] = normalised
    if args.api_key_env is not None:
        if not env.is_valid_env_name(args.api_key_env):
            payload = {
                "status": "invalid_value",
                "field": "api_key_env",
                "error": "use letters, digits and underscore, starting with a letter or underscore",
            }
            console.emit(args.json, payload, f"invalid api_key_env: {payload['error']}")
            return console.EXIT_ERROR
        provided["api_key_env"] = args.api_key_env

    def readiness(cfg: dict[str, Any]) -> dict[str, Any]:
        panel_url = net.normalise_url(cfg.get("panel_url")) or str(cfg.get("panel_url", ""))
        key_status = env.api_key_status(str(cfg.get("api_key_env", "")))
        if key_status.get("present"):
            source = key_status.get("source")
            line = f"configured: {panel_url} (key {cfg['api_key_env']} from {source})"
            return {
                "ready": True,
                "status": "configured",
                "details": {"panel_url": panel_url, "api_key": key_status},
                "line": line,
            }
        ask = (
            f"save {cfg['api_key_env']} in the OpenBot vault or set it in this command's "
            "environment; use openbot.list_api_keys / openbot.request_api_key for the vault"
        )
        line = f"configured url: {panel_url} (key {cfg['api_key_env']} is not available yet)"
        return {
            "ready": False,
            "status": "api_key_needed",
            "details": {
                "panel_url": panel_url,
                "api_key": key_status,
                "next": [ask],
            },
            "ask": ask,
            "line": line,
        }

    return setup_mod.run_setup(
        SLUG,
        defaults=DEFAULTS,
        provided=provided,
        required=("panel_url", "api_key_env"),
        prompts=PROMPTS,
        shared_root=args.shared_root,
        as_json=args.json,
        validate=_validate_field,
        readiness=readiness,
        dry_run=bool(args.dry_run),
    )


def cmd_status(args: Any) -> int:
    try:
        cfg = load_config(args.shared_root)
    except paths.PathError as exc:
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "shared_root_needed",
                "problems": [str(exc)],
                "next": ["pass --shared-root <Shared path> or set OPENBOT_SKILLS_HOME"],
            },
            console.EXIT_NEEDS_INPUT,
        )
    except skill_config.ConfigMissing as exc:
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "setup_required",
                "problems": [str(exc)],
                "next": ["run: python3 scripts/skill.py setup --url <panel address>"],
            },
            console.EXIT_NEEDS_INPUT,
        )

    key_status = env.api_key_status(cfg["api_key_env"])
    if not key_status.get("present"):
        problem = (
            f"API key {cfg['api_key_env']} is ambiguous in the vault"
            if key_status.get("source") == "ambiguous"
            else f"API key {cfg['api_key_env']} is not available"
        )
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "api_key_needed",
                "panel_url": cfg["panel_url"],
                "api_key": key_status,
                "problems": [problem],
                "next": [
                    "save the key in the OpenBot vault with openbot.request_api_key "
                    "or set it in the environment of this command"
                ],
            },
            console.EXIT_NEEDS_INPUT,
        )

    try:
        api, source = _api_from_config(cfg)
        result = api.get("project.all")
    except env.KeyMissing as exc:
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "api_key_needed",
                "panel_url": cfg["panel_url"],
                "api_key": exc.status,
                "problems": [str(exc)],
                "next": ["provide the API key through the OpenBot vault or environment"],
            },
            console.EXIT_NEEDS_INPUT,
        )
    except net.HttpError as exc:
        auth_failed = exc.status in (401, 403)
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "auth_failed" if auth_failed else "panel_error",
                "panel_url": cfg["panel_url"],
                "api_key": key_status,
                "problems": [str(exc)],
                "next": [
                    "replace the vault key once through openbot.request_api_key; do not loop"
                    if auth_failed
                    else "check the panel address and panel health"
                ],
            },
            console.EXIT_ERROR,
        )
    except net.NetError as exc:
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "panel_unavailable",
                "panel_url": cfg["panel_url"],
                "api_key": key_status,
                "problems": [str(exc)],
                "next": ["check panel reachability and the saved panel_url"],
            },
            console.EXIT_ERROR,
        )

    projects = len(result) if isinstance(result, (list, tuple)) else None
    payload: dict[str, Any] = {
        "ok": True,
        "status": "ready",
        "panel_url": cfg["panel_url"],
        "panel_url_source": cfg["panel_url_source"],
        "api_key": {**key_status, "resolved_from": source},
    }
    if projects is not None:
        payload["projects"] = projects
    if projects is not None:
        line = (
            f"ready: {cfg['panel_url']} "
            f"(key {cfg['api_key_env']} from {source}; {projects} projects)"
        )
    else:
        line = f"ready: {cfg['panel_url']} (key {cfg['api_key_env']} from {source})"
    return _status_payload(args.json, payload, console.EXIT_OK, human_line=line)


def cmd_gate(args: Any) -> int:
    try:
        cfg = load_config(args.shared_root)
    except paths.PathError:
        print(json.dumps({"wakeAgent": True, "reason": "shared_root_needed"}, ensure_ascii=True))
        return console.EXIT_OK
    except skill_config.ConfigMissing:
        decision, _state = gates.run_gate(
            SLUG,
            "gate",
            fingerprint_value=gates.fingerprint({"skill": SLUG, "config": "missing"}),
            blockers=["setup_required"],
            force=args.force,
            read_only=args.dry_run,
            shared_root=args.shared_root,
        )
        return console.EXIT_OK

    key_status = env.api_key_status(cfg["api_key_env"])
    fp_payload: dict[str, Any] = {
        "skill": SLUG,
        "panel_url": cfg["panel_url"],
        "api_key_env": cfg["api_key_env"],
        "key_present": bool(key_status.get("present")),
        "key_source": key_status.get("source"),
    }
    if key_status.get("path"):
        try:
            stat_info = pathlib.Path(str(key_status["path"])).stat()
            fp_payload["key_file"] = {
                "mtime_ns": stat_info.st_mtime_ns,
                "size": stat_info.st_size,
            }
        except OSError:
            fp_payload["key_file"] = "unreadable"
    blockers: list[str] = []
    if not key_status.get("present"):
        blockers.append(
            "api_key_ambiguous" if key_status.get("source") == "ambiguous" else "api_key_needed"
        )
    gates.run_gate(
        SLUG,
        "gate",
        fingerprint_value=gates.fingerprint(fp_payload),
        blockers=blockers,
        force=args.force,
        read_only=args.dry_run,
        shared_root=args.shared_root,
        detail={"panel_url": cfg["panel_url"], "api_key_env": cfg["api_key_env"]},
    )
    return console.EXIT_OK


def _parse_params(items: Sequence[str]) -> dict[str, str]:
    params: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"--param expects key=value, got {item!r}")
        key, value = item.split("=", 1)
        if not key:
            raise ValueError("--param has an empty key")
        params[key] = value
    return params


def _read_stdin_text() -> str:
    """Read piped text as UTF-8 regardless of the Windows console code page."""
    stream = getattr(sys.stdin, "buffer", None)
    if stream is not None:
        data = stream.read()
        if isinstance(data, bytes):
            return data.decode("utf-8-sig")
    return sys.stdin.read()


def _read_payload(args: Any) -> dict[str, Any]:
    raw = args.payload
    if raw is None and args.json_file is not None:
        if args.json_file == "-":
            raw = _read_stdin_text()
        else:
            raw = pathlib.Path(args.json_file).expanduser().read_text(encoding="utf-8")
    elif raw == "-":
        raw = _read_stdin_text()
    elif raw is None:
        raw = _read_stdin_text() if not sys.stdin.isatty() else None
    if raw is None:
        raise ValueError("post needs --json, --json-file or a JSON object on stdin")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"payload is not valid JSON: {exc}") from None
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    return payload


def cmd_get(args: Any) -> int:
    if not valid_endpoint(args.endpoint):
        print(f"error: not a valid endpoint name: {args.endpoint!r}", file=sys.stderr)
        return console.EXIT_ERROR
    try:
        params = _parse_params(args.param)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_ERROR
    try:
        cfg = load_config(args.shared_root)
    except (paths.PathError, skill_config.ConfigMissing) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_NEEDS_INPUT
    try:
        api, _source = _api_from_config(cfg)
        result = api.get(args.endpoint, **params)
    except env.KeyMissing as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_NEEDS_INPUT
    except (net.NetError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_ERROR
    console.print_json(result)
    return console.EXIT_OK


def cmd_post(args: Any) -> int:
    if not valid_endpoint(args.endpoint):
        print(f"error: not a valid endpoint name: {args.endpoint!r}", file=sys.stderr)
        return console.EXIT_ERROR
    try:
        payload = _read_payload(args)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_ERROR
    try:
        cfg = load_config(args.shared_root)
    except (paths.PathError, skill_config.ConfigMissing) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_NEEDS_INPUT
    if args.dry_run:
        console.print_json(
            {
                "dry_run": True,
                "method": "POST",
                "url": f"{cfg['panel_url']}/api/{args.endpoint}",
                "payload_keys": sorted(payload.keys()),
                "sent": False,
            }
        )
        return console.EXIT_OK
    try:
        api, _source = _api_from_config(cfg)
        result = api.post(args.endpoint, payload)
    except env.KeyMissing as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_NEEDS_INPUT
    except (net.NetError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return console.EXIT_ERROR
    console.print_json(result)
    return console.EXIT_OK


def cmd_verify(args: Any) -> int:
    try:
        cfg = load_config(args.shared_root)
        api, source = _api_from_config(cfg)
        result = api.get("project.all")
    except paths.PathError as exc:
        return _status_payload(
            args.json,
            {"ok": False, "status": "not_verified", "problems": [str(exc)]},
            console.EXIT_DIFF,
            human_line=f"not verified: {exc}",
        )
    except (skill_config.ConfigMissing, env.KeyMissing) as exc:
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "not_ready",
                "problems": [str(exc)],
                "next": ["run setup and provide the API key"],
            },
            console.EXIT_DIFF,
            human_line=f"not verified: {exc}",
        )
    except net.NetError as exc:
        return _status_payload(
            args.json,
            {
                "ok": False,
                "status": "not_verified",
                "problems": [str(exc)],
                "next": ["check panel reachability, panel_url and the API key"],
            },
            console.EXIT_DIFF,
            human_line=f"not verified: {exc}",
        )
    projects = len(result) if isinstance(result, (list, tuple)) else None
    payload: dict[str, Any] = {
        "ok": True,
        "status": "verified",
        "panel_url": cfg["panel_url"],
        "api_key": {"name": cfg["api_key_env"], "source": source},
    }
    if projects is not None:
        payload["projects"] = projects
    line = f"verified: {cfg['panel_url']} (project.all ok)"
    return _status_payload(args.json, payload, console.EXIT_OK, human_line=line)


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


def build_parser() -> console.Parser:
    parser = console.Parser(prog="skill.py", description="Dokploy panel access skill")
    sub = parser.add_subparsers(dest="command", required=True)

    child = sub.add_parser("describe", help="print the skill signature as JSON")
    child.set_defaults(func=cmd_describe)

    child = sub.add_parser("setup", help="save panel address and key name; report key status")
    child.add_argument("--url", help="Dokploy panel address, for example https://dokploy.example.com")
    child.add_argument("--api-key-env", help="environment or vault name holding the API key")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.add_argument("--dry-run", action="store_true", help="preview setup without writing files")
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_setup)

    child = sub.add_parser("status", help="read-only readiness check with a live project.all call")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_status)

    child = sub.add_parser("gate", help="deterministic wake decision")
    child.add_argument("--force", action="store_true", help="wake once regardless of state")
    child.add_argument(
        "--dry-run",
        action="store_true",
        help="report the decision without updating state",
    )
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.set_defaults(func=cmd_gate)

    child = sub.add_parser("get", help="GET a read-only panel endpoint")
    child.add_argument("endpoint")
    child.add_argument("--param", action="append", default=[], help="query value key=value; repeatable")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.set_defaults(func=cmd_get)

    child = sub.add_parser("post", help="POST a panel endpoint (write); supports --dry-run")
    child.add_argument("endpoint")
    source = child.add_mutually_exclusive_group()
    source.add_argument("--json", dest="payload", help="JSON object string; use - to read stdin")
    source.add_argument("--json-file", help="file holding a JSON object; use - to read stdin")
    child.add_argument("--dry-run", action="store_true", help="show the plan without sending or printing values")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.set_defaults(func=cmd_post)

    child = sub.add_parser("verify", help="re-read project.all to confirm config and key work")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_verify)

    child = sub.add_parser("uninstall", help="remove only this skill's managed data folder")
    mode = child.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true", help="delete the managed data folder")
    mode.add_argument("--dry-run", action="store_true", help="list files only (default)")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.add_argument("--json", action="store_true")
    child.set_defaults(func=cmd_uninstall)

    child = sub.add_parser("selftest", help="run the offline end-to-end test suite")
    child.set_defaults(func=cmd_selftest)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(None if argv is None else list(argv))
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
