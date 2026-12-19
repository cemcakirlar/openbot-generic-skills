#!/usr/bin/env python3
"""Single entry point for the comfyui-server-access skill.

Common commands: describe, setup, status, gate, verify, uninstall, selftest.
Capability commands: health, run, queue, fetch, upload, discover, request.

Exit codes: 0 ok/ready, 1 error, 2 setup/answer/secret needed, 3 verification mismatch.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import urllib.request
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
    gates,
    net,
    paths,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations import comfyui  # noqa: E402

SLUG = "comfyui-server-access"
VERSION = "1.1.0"
CONFIG_SCOPE = "host-shared"
CONFIG_POLICY = (
    "Read <Shared>/openbot-config/skills/comfyui-server-access/config.json "
    "(and runtime COMFYUI_* overrides). If missing, ASK the owner and save via "
    "setup; never guess URLs or search other agents, hosts, or repositories."
)
OUT_DIR_BEHAVIOR = {
    "default": "",
    "run": "empty skips downloading outputs unless --out-dir or COMFYUI_OUT_DIR is passed",
    "fetch": "empty downloads to the caller's current working directory (.) unless --out-dir or COMFYUI_OUT_DIR is passed",
}
SUMMARY = (
    "Talk to any ComfyUI server over HTTP and WebSocket: health, verbatim API "
    "workflow execution, progress tracking, history/media fetch, uploads, "
    "node/model discovery, queue control, and raw requests."
)
LOCAL_URL = "http://127.0.0.1:8188"
TARGET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
DEFAULTS: dict[str, Any] = {
    "default_target": "",
    "targets": {},
    "http_timeout": 10,
    "run_timeout": 600,
    "out_dir": "",
}
COMMANDS = {
    "describe": "print this skill signature as JSON",
    "setup": "configure host-shared ComfyUI targets (asks when URL is missing unless --probe-local; supports --dry-run and --verify)",
    "status": "read-only readiness check including live /system_stats and /prompt",
    "gate": "deterministic wake decision: missing/stale config or changed target state",
    "health": "probe /system_stats and /prompt for one or --all targets",
    "run": "POST an API-format workflow graph verbatim and wait via /ws or /history (--dry-run)",
    "queue": "inspect queue or apply --interrupt/--cancel/--clear/--free (--dry-run)",
    "fetch": "fetch outputs from /history/{id} or a file spec via /view",
    "upload": "upload media through /upload/image and print its LoadImage reference (--dry-run)",
    "discover": "list model folders, model files, embeddings, nodes, or one node schema",
    "request": "raw HTTP request to any ComfyUI endpoint (--dry-run on non-GET)",
    "verify": "re-read target liveness and config; exit 3 on mismatch",
    "uninstall": "list then remove only this skill's managed data folder (--dry-run | --yes)",
    "selftest": "run offline unit and fake HTTP/WebSocket end-to-end tests",
}


class _SetupNeeded(RuntimeError):
    """Configuration or one or more named secret keys are missing (exit 2)."""

    def __init__(self, message: str, *, missing_keys: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.missing_keys: list[dict[str, str]] = list(missing_keys or [])


def _setup_needed_extra(exc: _SetupNeeded) -> dict[str, Any]:
    if not exc.missing_keys:
        return {}
    key_names = [item["key"] for item in exc.missing_keys]
    return {
        "missing_keys": exc.missing_keys,
        "next": [
            "check saved keys with openbot.list_api_keys",
            "request missing key(s) via openbot.request_api_key: " + ", ".join(key_names),
            "never paste secret values in chat or config.json; rerun status/verify once saved",
        ],
    }


def _ask(as_json: bool, status: str, ask_text: str, extra: dict[str, Any] | None = None) -> int:
    payload: dict[str, Any] = {"ok": False, "status": status, "ask": ask_text}
    if extra:
        payload.update(extra)
    return console.emit_payload(as_json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask_text}")


def _emit_error(as_json: bool, exc: comfyui.ComfyError | Exception, *, status: str = "error") -> int:
    payload: dict[str, Any] = {"ok": False, "status": status, "error": str(exc)}
    if isinstance(exc, comfyui.ComfyError):
        if exc.status_code is not None:
            payload["status_code"] = exc.status_code
        if exc.detail is not None:
            payload["server_error"] = exc.detail
    return console.emit_payload(as_json, payload, console.EXIT_ERROR, f"error: {exc}")


def _read_existing(shared_root: str | None) -> dict[str, Any]:
    path = paths.config_path(SLUG, shared_root)
    if not path.is_file():
        return {}
    return skill_config.read_raw(SLUG, shared_root=shared_root)


def _load_cfg(shared_root: str | None = None) -> dict[str, Any]:
    cfg = skill_config.load(SLUG, DEFAULTS, shared_root=shared_root)
    if not isinstance(cfg.get("targets"), dict):
        raise skill_config.ConfigMissing("targets in config must be a JSON object")
    return cfg


def _probe_local(url: str = LOCAL_URL, timeout: float = 1.5) -> bool:
    req = urllib.request.Request(
        f"{url}/system_stats",
        headers={"Accept": "application/json", "User-Agent": comfyui.DEFAULT_USER_AGENT},
    )
    try:
        with net.open_url(req, timeout=timeout) as resp:
            data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
        return resp.status == 200 and isinstance(data, dict)
    except Exception:
        return False


def _validate_shared_out_dir(raw: str) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    candidate = pathlib.Path(cleaned).expanduser()
    agent_id = audit.detect_agent_id(candidate)
    if agent_id:
        return (
            "out_dir points inside an agent-private folder under Agents/, "
            f"but config.json is {CONFIG_SCOPE} across every agent on this host. "
            "Leave out_dir empty (\"\") and pass --out-dir or COMFYUI_OUT_DIR per call, "
            "or choose a host-approved shared directory."
        )
    return None


def _changed_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    changed: list[str] = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            changed.append(key)
    return changed


def _parse_headers(items: Sequence[str] | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in items or []:
        header, sep, key_name = item.partition("=")
        header = header.strip()
        key_name = key_name.strip()
        if not sep or not header or not env.is_valid_env_name(key_name):
            raise ValueError(f"--header expects HEADER=KEY_NAME, got {item!r}")
        if any(ch in header for ch in ("\r", "\n", "\x00")):
            raise ValueError(f"invalid header name: {header!r}")
        headers[header] = key_name
    return headers


def _store_target(
    values: dict[str, Any],
    name: str,
    url: str,
    note: str | None,
    headers: dict[str, str],
    make_default: bool,
) -> dict[str, Any]:
    if not TARGET_NAME_RE.match(name):
        raise ValueError(f"target name must use letters, digits, dot, dash, or underscore: {name!r}")
    targets = dict(values.get("targets") or {})
    existing = targets.get(name)
    entry = dict(existing) if isinstance(existing, dict) else {}
    entry["url"] = url
    if note is not None:
        entry["note"] = note
    elif "note" not in entry:
        entry["note"] = ""
    current_headers = entry.get("headers_from_keys")
    merged_headers = dict(current_headers) if isinstance(current_headers, dict) else {}
    merged_headers.update(headers)
    entry["headers_from_keys"] = merged_headers
    targets[name] = entry
    values["targets"] = targets
    if make_default or not values.get("default_target") or values["default_target"] not in targets:
        values["default_target"] = name
    return values


def _resolve_target(
    cfg: dict[str, Any],
    target_arg: str | None = None,
) -> comfyui.TargetConfig:
    targets = cfg.get("targets") or {}
    if not isinstance(targets, dict) or not targets:
        raise _SetupNeeded("no ComfyUI targets configured; run setup --url <base-url>")

    target_name = (
        (target_arg or "").strip()
        or os.environ.get("COMFYUI_TARGET", "").strip()
        or str(cfg.get("default_target") or "").strip()
    )
    if not target_name:
        raise _SetupNeeded("no target selected and default_target is unset; run setup --url <base-url> --default")

    entry = targets.get(target_name)
    if not isinstance(entry, dict) or not entry.get("url"):
        available = ", ".join(sorted(targets)) or "(none)"
        if target_arg or os.environ.get("COMFYUI_TARGET", "").strip():
            raise comfyui.ComfyError(f"unknown target '{target_name}'. Available: {available}")
        raise _SetupNeeded(f"target '{target_name}' is not configured; run setup --url <base-url>")

    env_url = os.environ.get("COMFYUI_URL", "").strip()
    if env_url:
        url = net.normalise_url(env_url)
        if not url:
            raise comfyui.ComfyError("COMFYUI_URL is not a valid http(s) base URL")
    else:
        url = net.normalise_url(str(entry["url"]))
        if not url:
            raise _SetupNeeded(
                f"target '{target_name}' has an invalid base URL in config; run setup --url <base-url> --name {target_name}"
            )

    headers = dict(comfyui.DEFAULT_HEADERS)
    key_map = entry.get("headers_from_keys") or {}
    if not isinstance(key_map, dict):
        raise comfyui.ComfyError(f"invalid headers_from_keys for target '{target_name}'")
    missing: list[dict[str, str]] = []
    for header_name, raw_key in key_map.items():
        key_name = str(raw_key).strip()
        if not env.is_valid_env_name(key_name):
            raise comfyui.ComfyError(f"invalid key name for header '{header_name}' on target '{target_name}'")
        try:
            secret_value, _source = env.resolve_api_key(key_name)
        except env.KeyMissing as exc:
            missing.append(
                {
                    "header": str(header_name),
                    "key": key_name,
                    "reason": str(exc.status.get("source") or "missing"),
                }
            )
            continue
        headers[str(header_name)] = secret_value
    if missing:
        pairs = ", ".join(f"{item['header']}={item['key']}" for item in missing)
        key_names = ", ".join(item["key"] for item in missing)
        raise _SetupNeeded(
            f"missing secret key(s) on target '{target_name}': {pairs}. "
            f"Check openbot.list_api_keys and request {key_names} via openbot.request_api_key; "
            "never paste secret values in chat or config.json.",
            missing_keys=missing,
        )

    return comfyui.TargetConfig(
        name=target_name,
        url=url,
        headers=headers,
        note=str(entry.get("note") or ""),
        raw_entry=dict(entry),
        global_defaults=dict(cfg),
    )


def _layered_setting(
    cli_value: Any,
    env_key: str,
    target: comfyui.TargetConfig,
    config_key: str,
    fallback: Any = None,
) -> tuple[Any, str]:
    if cli_value is not None:
        return cli_value, "cli"
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return env_val, env_key
    if config_key in target.raw_entry and target.raw_entry[config_key] is not None:
        return target.raw_entry[config_key], f"targets.{target.name}.{config_key}"
    if config_key in target.global_defaults and target.global_defaults[config_key] is not None:
        return target.global_defaults[config_key], config_key
    return fallback, "default"


def _resolve_timeout(
    cli_value: float | None,
    target: comfyui.TargetConfig,
    *,
    kind: str = "http",
    fallback: float = 10.0,
) -> float:
    env_key, config_key = ("COMFYUI_RUN_TIMEOUT", "run_timeout") if kind == "run" else ("COMFYUI_HTTP_TIMEOUT", "http_timeout")
    raw, source = _layered_setting(cli_value, env_key, target, config_key, fallback)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise comfyui.ComfyError(f"invalid timeout from {source}: {raw!r}") from None
    if value <= 0:
        raise comfyui.ComfyError(f"timeout from {source} must be positive, got {value}")
    return value


def _resolve_out_dir(
    cli_value: pathlib.Path | None,
    target: comfyui.TargetConfig,
    *,
    fallback: pathlib.Path | None = None,
) -> pathlib.Path | None:
    raw, _ = _layered_setting(cli_value, "COMFYUI_OUT_DIR", target, "out_dir", fallback)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    return raw if isinstance(raw, pathlib.Path) else pathlib.Path(str(raw).strip()).expanduser()


def _format_health(result: dict[str, Any]) -> str:
    label = f"{result['target']} ({result['url']})" if result.get("url") else str(result["target"])
    if not result["ok"]:
        return f"[DOWN] {label} | {result['latency_ms']} ms | {result['error']}"
    parts = [
        f"[OK] {label}",
        f"{result['latency_ms']} ms",
        f"ComfyUI {result.get('comfyui_version') or '?'}",
        f"queue: {result.get('queue_remaining') if result.get('queue_remaining') is not None else '?'}",
    ]
    if result.get("ram_free_gib") is not None and result.get("ram_total_gib") is not None:
        parts.append(f"RAM free: {result['ram_free_gib']}/{result['ram_total_gib']} GiB")
    for dev in result.get("devices") or []:
        if dev.get("vram_free_gib") is not None and dev.get("vram_total_gib") is not None:
            dev_name = str(dev.get("name") or dev.get("type") or "device").split(":")[0].strip()
            parts.append(f"{dev_name} VRAM free: {dev['vram_free_gib']}/{dev['vram_total_gib']} GiB")
    return " | ".join(parts)


def _format_node_schema(node_class: str, info: dict[str, Any]) -> str:
    lines = [
        f"{node_class} (category: {info.get('category') or '-'}, output: {', '.join(info.get('output') or []) or '-'})"
    ]
    input_block = info.get("input") or {}
    for section in ("required", "optional"):
        fields = input_block.get(section)
        if not isinstance(fields, dict) or not fields:
            continue
        lines.append(f"  {section}:")
        for name, spec in fields.items():
            if isinstance(spec, list) and spec:
                head = spec[0]
                if isinstance(head, list):
                    preview = ", ".join(str(x) for x in head[:5])
                    more = f", ... (+{len(head) - 5})" if len(head) > 5 else ""
                    lines.append(f"    {name}: CHOICE[{preview}{more}]")
                else:
                    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
                    default_str = f" default={opts['default']!r}" if "default" in opts else ""
                    lines.append(f"    {name}: {head}{default_str}")
            else:
                lines.append(f"    {name}: {spec!r}")
    return "\n".join(lines)


def _probe_all_or_one(
    cfg: dict[str, Any],
    *,
    all_targets: bool,
    target_arg: str | None,
    timeout_arg: float | None,
) -> tuple[bool, list[dict[str, Any]]]:
    if all_targets and target_arg:
        raise comfyui.ComfyError("--all cannot be combined with --target")
    names = sorted((cfg.get("targets") or {}).keys()) if all_targets else [target_arg or ""]
    results: list[dict[str, Any]] = []
    for name in names:
        target = _resolve_target(cfg, target_arg=(name or None) if all_targets else target_arg)
        timeout = _resolve_timeout(timeout_arg, target, kind="http", fallback=10.0)
        results.append(comfyui.probe_target(target, timeout=timeout))
    return all(item["ok"] for item in results), results


def cmd_describe(_args: argparse.Namespace) -> int:
    console.print_json(
        {
            "ok": True,
            "name": SLUG,
            "version": VERSION,
            "kind": "capability",
            "summary": SUMMARY,
            "config_scope": CONFIG_SCOPE,
            "config_policy": CONFIG_POLICY,
            "config_keys": sorted(DEFAULTS.keys()),
            "defaults": dict(DEFAULTS),
            "out_dir_behavior": OUT_DIR_BEHAVIOR,
            "secrets": "per-target headers_from_keys mapping HTTP header -> env/Vault key name",
            "commands": COMMANDS,
            "skillkit": {
                "api": _SKILLKIT["api"],
                "version": _SKILLKIT["version"],
                "source": _SKILLKIT["source"],
                "path": _SKILLKIT["lib_dir"],
            },
            "exit_codes": {"0": "ok", "1": "error", "2": "setup_needed", "3": "mismatch"},
        }
    )
    return console.EXIT_OK


def cmd_setup(args: argparse.Namespace) -> int:
    shared_root = args.shared_root
    try:
        cfg_path = paths.config_path(SLUG, shared_root)
        manifest_path = paths.manifest_path(SLUG, shared_root)
    except paths.PathError as exc:
        return console.emit_shared_root_ask(args.json, "setup", exc)

    try:
        existing = _read_existing(shared_root)
    except skill_config.ConfigMissing as exc:
        return _emit_error(args.json, exc, status="config_invalid")

    values: dict[str, Any] = dict(DEFAULTS)
    values.update(existing)
    values["targets"] = dict(existing.get("targets") or {}) if isinstance(existing.get("targets"), dict) else {}

    for key, val in (
        ("http_timeout", args.http_timeout),
        ("run_timeout", args.run_timeout),
    ):
        if val is not None:
            if val <= 0:
                return console.emit_invalid(args.json, key, "must be positive")
            values[key] = val
    if args.out_dir is not None:
        raw_out_dir = str(args.out_dir).strip()
        out_dir_err = _validate_shared_out_dir(raw_out_dir)
        if out_dir_err:
            return console.emit_invalid(args.json, "out_dir", out_dir_err)
        values["out_dir"] = raw_out_dir

    config_exists = cfg_path.is_file()

    def _finish_verify(
        payload: dict[str, Any],
        text_line: str,
        *,
        target_name: str | None = None,
    ) -> int:
        if not args.verify:
            return console.emit_payload(args.json, payload, console.EXIT_OK, text_line)
        if args.dry_run:
            payload["verify_skipped"] = True
            return console.emit_payload(args.json, payload, console.EXIT_OK, f"{text_line} (verify skipped in dry-run)")
        vcode, vpayload = _readiness_check(
            argparse.Namespace(
                shared_root=shared_root,
                all=False,
                target=target_name,
                timeout=None,
            )
        )
        payload["verified"] = vcode == console.EXIT_OK
        payload["verify"] = vpayload
        if vcode == console.EXIT_NEEDS_INPUT:
            payload["ok"] = False
            payload["status"] = vpayload.get("status", "setup_needed")
            if vpayload.get("ask"):
                payload["ask"] = vpayload["ask"]
            if vpayload.get("missing_keys"):
                payload["missing_keys"] = vpayload["missing_keys"]
            if vpayload.get("next"):
                payload["next"] = vpayload["next"]
            return console.emit_payload(args.json, payload, vcode, f"{text_line}\nASK: {vpayload.get('ask')}")
        if vcode != console.EXIT_OK:
            payload["ok"] = False
            payload["status"] = vpayload.get("status", "unreachable")
            if vpayload.get("error"):
                payload["error"] = vpayload["error"]
            detail = "; ".join(_format_health(item) for item in (vpayload.get("results") or [])) or str(
                vpayload.get("error") or "verification failed"
            )
            return console.emit_payload(args.json, payload, vcode, f"{text_line}\n{detail}")
        detail = "; ".join(_format_health(item) for item in (vpayload.get("results") or []))
        return console.emit_payload(args.json, payload, console.EXIT_OK, f"{text_line}\n{detail}")

    if args.remove_target:
        if args.verify:
            return console.emit_invalid(args.json, "verify", "--verify cannot be combined with --remove-target")
        remove_name = str(args.remove_target).strip()
        if remove_name not in values["targets"]:
            return console.emit_invalid(args.json, "remove_target", f"unknown target {remove_name!r}")
        values["targets"].pop(remove_name)
        if values.get("default_target") == remove_name:
            remaining = sorted(values["targets"])
            values["default_target"] = remaining[0] if remaining else ""
        changed = _changed_fields(existing, values)
        if not args.dry_run:
            skill_config.save(SLUG, values, shared_root=shared_root)
            skill_config.write_manifest(SLUG, shared_root=shared_root)
        audit.set_meta(
            args,
            {
                "config_scope": CONFIG_SCOPE,
                "changed": changed,
                "removed_target": remove_name,
                "default_target": values["default_target"],
            },
        )
        payload = {
            "ok": True,
            "dry_run": bool(args.dry_run),
            "status": "would_remove" if args.dry_run else "removed",
            "config_scope": CONFIG_SCOPE,
            "changed": changed,
            "removed_target": remove_name,
            "default_target": values["default_target"],
            "targets": sorted(values["targets"]),
            "config": str(cfg_path),
        }
        return console.emit_payload(
            args.json,
            payload,
            console.EXIT_OK,
            f"{'dry-run ' if args.dry_run else ''}removed target: {remove_name}",
        )

    if not args.url and (args.header or args.note is not None or args.default):
        return console.emit_invalid(args.json, "url", "--header, --note, and --default require --url")

    try:
        headers = _parse_headers(args.header)
    except ValueError as exc:
        return console.emit_invalid(args.json, "header", str(exc))

    source = ""
    if args.url:
        url = net.normalise_url(args.url)
        if not url:
            return console.emit_invalid(args.json, "url", f"not a valid http(s) base URL: {args.url!r}")
        name = (args.name or "local").strip()
        source = "cli"
    elif values["targets"] and args.name is None:
        default = str(values.get("default_target") or next(iter(values["targets"])))
        entry = values["targets"].get(default) if isinstance(values["targets"].get(default), dict) else {}
        changed = _changed_fields(existing, values)
        needs_write = (not config_exists) or bool(changed)
        if not args.dry_run and (needs_write or not manifest_path.is_file()):
            if needs_write:
                skill_config.save(SLUG, values, shared_root=shared_root)
            skill_config.write_manifest(SLUG, shared_root=shared_root)
        audit.set_meta(
            args,
            {
                "config_scope": CONFIG_SCOPE,
                "changed": changed,
                "default_target": default,
                "out_dir_set": bool(values["out_dir"]),
            },
        )
        if args.dry_run:
            status = "would_write" if needs_write else "unchanged"
            prefix = "dry-run "
        else:
            status = "updated" if needs_write else "configured"
            prefix = ""
        payload = {
            "ok": True,
            "dry_run": bool(args.dry_run),
            "status": status,
            "config_scope": CONFIG_SCOPE,
            "changed": changed,
            "default_target": default,
            "url": (entry or {}).get("url"),
            "targets": sorted(values["targets"]),
            "http_timeout": values["http_timeout"],
            "run_timeout": values["run_timeout"],
            "out_dir": values["out_dir"],
            "out_dir_behavior": OUT_DIR_BEHAVIOR,
            "config": str(cfg_path),
            "manifest": str(manifest_path),
        }
        line = (
            f"{prefix}{status}: {default} -> {(entry or {}).get('url')} "
            f"(scope={CONFIG_SCOPE}, out_dir={values['out_dir']!r}, {cfg_path})"
        )
        return _finish_verify(payload, line, target_name=default)
    else:
        name = (args.name or "local").strip()
        env_url = os.environ.get("COMFYUI_URL", "").strip()
        url = ""
        if env_url:
            url = net.normalise_url(env_url)
            if not url:
                return console.emit_invalid(args.json, "COMFYUI_URL", "not a valid http(s) base URL")
            source = "COMFYUI_URL"
        elif args.probe_local and _probe_local():
            url = LOCAL_URL
            source = "probe"
        if not url:
            return _ask(
                args.json,
                "url_needed",
                "what is the approved ComfyUI server base URL for this host? "
                "Do not guess or search other hosts' repositories or workspaces. "
                "Run: python3 scripts/skill.py setup --url <base-url> [--name <target>] "
                "[--header HEADER=KEY_NAME] (or pass --probe-local to check http://127.0.0.1:8188).",
                {
                    "field": "url",
                    "config_scope": CONFIG_SCOPE,
                    "config_policy": CONFIG_POLICY,
                },
            )

    try:
        _store_target(values, name, url, args.note, headers, bool(args.default))
    except ValueError as exc:
        return console.emit_invalid(args.json, "target", str(exc))

    changed = _changed_fields(existing, values)
    needs_write = (not config_exists) or bool(changed)
    stored_entry = values["targets"].get(name) if isinstance(values["targets"].get(name), dict) else {}
    stored_headers = dict(stored_entry.get("headers_from_keys") or {}) if isinstance(stored_entry, dict) else {}
    if not args.dry_run and (needs_write or not manifest_path.is_file()):
        if needs_write:
            skill_config.save(SLUG, values, shared_root=shared_root)
        skill_config.write_manifest(SLUG, shared_root=shared_root)
    audit.set_meta(
        args,
        {
            "config_scope": CONFIG_SCOPE,
            "changed": changed,
            "target": name,
            "default_target": values["default_target"],
            "source": source,
            "headers_from_keys": stored_headers,
            "out_dir_set": bool(values["out_dir"]),
        },
    )
    payload = {
        "ok": True,
        "dry_run": bool(args.dry_run),
        "status": "would_write" if args.dry_run else "written",
        "config_scope": CONFIG_SCOPE,
        "changed": changed,
        "target": name,
        "url": url,
        "default_target": values["default_target"],
        "targets": sorted(values["targets"]),
        "headers_from_keys": stored_headers,
        "http_timeout": values["http_timeout"],
        "run_timeout": values["run_timeout"],
        "out_dir": values["out_dir"],
        "out_dir_behavior": OUT_DIR_BEHAVIOR,
        "source": source,
        "config": str(cfg_path),
        "manifest": str(manifest_path),
    }
    line = (
        f"{'dry-run ' if args.dry_run else ''}written: {name} -> {url} "
        f"(scope={CONFIG_SCOPE}, source={source}, out_dir={values['out_dir']!r}; {cfg_path})"
    )
    return _finish_verify(payload, line, target_name=name)


def _readiness_check(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    try:
        cfg = _load_cfg(args.shared_root)
    except paths.PathError as exc:
        return console.EXIT_NEEDS_INPUT, {"ok": False, "status": "shared_root_needed", "ask": str(exc)}
    except skill_config.ConfigMissing as exc:
        return console.EXIT_NEEDS_INPUT, {"ok": False, "status": "setup_needed", "ask": str(exc)}
    try:
        all_ok, results = _probe_all_or_one(
            cfg,
            all_targets=bool(getattr(args, "all", False)),
            target_arg=getattr(args, "target", None),
            timeout_arg=getattr(args, "timeout", None),
        )
    except _SetupNeeded as exc:
        body: dict[str, Any] = {"ok": False, "status": "setup_needed", "ask": str(exc)}
        body.update(_setup_needed_extra(exc))
        return console.EXIT_NEEDS_INPUT, body
    except comfyui.ComfyError as exc:
        return console.EXIT_ERROR, {"ok": False, "status": "error", "error": str(exc)}
    status = "ready" if all_ok else "unreachable"
    return (
        console.EXIT_OK if all_ok else console.EXIT_ERROR,
        {"ok": all_ok, "status": status, "results": results},
    )


def cmd_status(args: argparse.Namespace) -> int:
    code, payload = _readiness_check(args)
    if args.json:
        console.print_json(payload)
    elif payload.get("ask"):
        print(f"ASK: {payload['ask']}")
    elif payload.get("results"):
        for item in payload["results"]:
            print(_format_health(item))
    else:
        print(f"error: {payload.get('error')}")
    return code


def cmd_verify(args: argparse.Namespace) -> int:
    code, payload = _readiness_check(args)
    exit_code = console.EXIT_OK if code == console.EXIT_OK else console.EXIT_DIFF
    payload["verified"] = code == console.EXIT_OK
    if args.json:
        console.print_json(payload)
    elif code == console.EXIT_OK:
        for item in payload.get("results") or []:
            print(_format_health(item))
    elif payload.get("ask"):
        print(f"mismatch: {payload['ask']}")
    elif payload.get("results"):
        for item in payload["results"]:
            print(_format_health(item))
    else:
        print(f"mismatch: {payload.get('error')}")
    return exit_code


def cmd_gate(args: argparse.Namespace) -> int:
    try:
        cfg = _load_cfg(args.shared_root)
    except paths.PathError:
        console.print_json({"wakeAgent": True, "reason": "shared_root_needed"})
        return console.EXIT_OK
    except skill_config.ConfigMissing:
        decision, _ = gates.run_gate(
            SLUG,
            "health",
            fingerprint_value="unconfigured",
            blockers=["setup_needed"],
            force=args.force,
            read_only=args.dry_run,
            shared_root=args.shared_root,
        )
        return console.EXIT_OK if decision is not None else console.EXIT_ERROR

    try:
        target = _resolve_target(cfg, target_arg=args.target)
    except _SetupNeeded as exc:
        gates.run_gate(
            SLUG,
            "health",
            fingerprint_value=f"setup_needed:{exc}",
            blockers=["setup_needed"],
            force=args.force,
            read_only=args.dry_run,
            shared_root=args.shared_root,
        )
        return console.EXIT_OK
    except comfyui.ComfyError as exc:
        gates.run_gate(
            SLUG,
            "health",
            fingerprint_value=f"error:{exc}",
            blockers=["target_error"],
            force=args.force,
            read_only=args.dry_run,
            shared_root=args.shared_root,
        )
        return console.EXIT_OK

    timeout = _resolve_timeout(args.timeout, target, kind="http", fallback=10.0)
    probe = comfyui.probe_target(target, timeout=timeout)
    fingerprint = json.dumps(
        {
            "target": target.name,
            "url": target.url,
            "ok": probe["ok"],
            "version": probe.get("comfyui_version"),
        },
        sort_keys=True,
    )
    blockers = [] if probe["ok"] else ["server_unreachable"]
    gates.run_gate(
        SLUG,
        "health",
        fingerprint_value=fingerprint,
        blockers=blockers,
        force=args.force,
        read_only=args.dry_run,
        shared_root=args.shared_root,
    )
    return console.EXIT_OK


def _with_target(args: argparse.Namespace) -> tuple[comfyui.TargetConfig | None, int | None]:
    try:
        cfg = _load_cfg(args.shared_root)
        return _resolve_target(cfg, target_arg=args.target), None
    except paths.PathError as exc:
        return None, console.emit_shared_root_ask(args.json, args.command, exc)
    except skill_config.ConfigMissing as exc:
        return None, _ask(args.json, "setup_needed", str(exc))
    except _SetupNeeded as exc:
        return None, _ask(args.json, "setup_needed", str(exc), _setup_needed_extra(exc))
    except comfyui.ComfyError as exc:
        return None, _emit_error(args.json, exc)


def cmd_health(args: argparse.Namespace) -> int:
    try:
        cfg = _load_cfg(args.shared_root)
        all_ok, results = _probe_all_or_one(
            cfg,
            all_targets=args.all,
            target_arg=args.target,
            timeout_arg=args.timeout,
        )
    except paths.PathError as exc:
        return console.emit_shared_root_ask(args.json, "health", exc)
    except skill_config.ConfigMissing as exc:
        return _ask(args.json, "setup_needed", str(exc))
    except _SetupNeeded as exc:
        return _ask(args.json, "setup_needed", str(exc), _setup_needed_extra(exc))
    except comfyui.ComfyError as exc:
        return _emit_error(args.json, exc)

    if args.json:
        console.print_json({"ok": all_ok, "results": results})
    else:
        for item in results:
            print(_format_health(item))
    return console.EXIT_OK if all_ok else console.EXIT_ERROR


def cmd_run(args: argparse.Namespace) -> int:
    target, err_code = _with_target(args)
    if err_code is not None or target is None:
        return err_code or console.EXIT_ERROR
    try:
        workflow = comfyui.load_workflow(args.workflow)
        run_timeout = _resolve_timeout(args.timeout, target, kind="run", fallback=600.0)
        http_timeout = _resolve_timeout(None, target, kind="http", fallback=30.0)
        out_dir = _resolve_out_dir(args.out_dir, target, fallback=None)
    except comfyui.ComfyError as exc:
        return _emit_error(args.json, exc)

    if args.dry_run:
        payload = {
            "ok": True,
            "dry_run": True,
            "target": target.name,
            "url": target.url,
            "node_count": len(workflow),
            "wait": not args.no_wait,
            "out_dir": str(out_dir) if out_dir else None,
        }
        return console.emit_payload(
            args.json,
            payload,
            console.EXIT_OK,
            f"dry run: would POST {len(workflow)} node(s) to {target.name} ({target.url}/prompt)",
        )

    try:
        result = comfyui.execute_workflow(
            target,
            workflow,
            wait=not args.no_wait,
            timeout=run_timeout,
            http_timeout=http_timeout,
            out_dir=out_dir,
            quiet=args.quiet or args.json,
        )
    except (comfyui.ComfyError, OSError) as exc:
        return _emit_error(args.json, exc)

    if args.json:
        console.print_json(result)
        return console.EXIT_OK if result["ok"] else console.EXIT_ERROR
    if result["status"] == "queued":
        print(f"queued prompt_id={result['prompt_id']} number={result.get('number')}")
        return console.EXIT_OK
    print(
        f"[{str(result['status']).upper()}] prompt_id={result['prompt_id']} "
        f"({result.get('wait_mode')}, {result.get('elapsed_s')}s)"
    )
    for item in result.get("outputs") or []:
        print(f"  output: {item['type']}/{item['subfolder']}/{item['filename']}".replace("//", "/"))
    for path in result.get("downloaded") or []:
        print(f"  saved:  {path}")
    if result.get("error"):
        print(result["error"], file=sys.stderr)
    return console.EXIT_OK if result["ok"] else console.EXIT_ERROR


def cmd_queue(args: argparse.Namespace) -> int:
    target, err_code = _with_target(args)
    if err_code is not None or target is None:
        return err_code or console.EXIT_ERROR
    planned: list[str] = []
    if args.interrupt:
        planned.append("interrupt")
    if args.clear:
        planned.append("clear")
    if args.cancel:
        planned.append(f"cancel({len(args.cancel)})")
    if args.free:
        planned.append("free")
    if args.dry_run and planned:
        payload = {
            "ok": True,
            "dry_run": True,
            "target": target.name,
            "actions": planned,
            "cancel_ids": list(args.cancel),
        }
        return console.emit_payload(
            args.json,
            payload,
            console.EXIT_OK,
            f"dry run: would apply {', '.join(planned)} on {target.name}",
        )
    try:
        timeout = _resolve_timeout(args.timeout, target, kind="http", fallback=10.0)
        payload = comfyui.apply_queue_actions(
            target,
            interrupt=args.interrupt,
            cancel=args.cancel,
            clear=args.clear,
            free=args.free,
            timeout=timeout,
        )
    except comfyui.ComfyError as exc:
        return _emit_error(args.json, exc)
    if args.json:
        console.print_json(payload)
    else:
        if payload["actions"]:
            print(f"{target.name}: applied {', '.join(payload['actions'])}")
        print(f"{target.name}: running={len(payload['running'])} pending={len(payload['pending'])}")
        for item in payload["running"]:
            print(f"  [running #{item['number']}] {item['prompt_id']}")
        for item in payload["pending"]:
            print(f"  [pending #{item['number']}] {item['prompt_id']}")
    return console.EXIT_OK


def cmd_fetch(args: argparse.Namespace) -> int:
    target, err_code = _with_target(args)
    if err_code is not None or target is None:
        return err_code or console.EXIT_ERROR
    try:
        timeout = _resolve_timeout(args.timeout, target, kind="http", fallback=60.0)
        out_dir = _resolve_out_dir(args.out_dir, target, fallback=pathlib.Path(".")) or pathlib.Path(".")
        if args.prompt_id:
            entry = comfyui.fetch_history_entry(target, args.prompt_id, timeout=min(timeout, 30.0))
            outputs = comfyui.extract_outputs(entry)
            downloaded = (
                []
                if args.list_only or not outputs
                else comfyui.download_outputs(target, outputs, out_dir, timeout=timeout)
            )
            payload: dict[str, Any] = {
                "ok": True,
                "target": target.name,
                "prompt_id": args.prompt_id,
                "outputs": outputs,
                "downloaded": downloaded,
            }
        else:
            if args.list_only:
                raise comfyui.ComfyError("--list-only can only be used with --prompt-id")
            item = comfyui.parse_file_spec(args.file)
            downloaded = comfyui.download_outputs(target, [item], out_dir, timeout=timeout)
            payload = {"ok": True, "target": target.name, "outputs": [item], "downloaded": downloaded}
    except comfyui.ComfyError as exc:
        return _emit_error(args.json, exc)
    if args.json:
        console.print_json(payload)
    else:
        for item in payload["outputs"]:
            print(f"output: {item['type']}/{item['subfolder']}/{item['filename']}".replace("//", "/"))
        for path in payload["downloaded"]:
            print(f"saved:  {path}")
    return console.EXIT_OK


def cmd_upload(args: argparse.Namespace) -> int:
    target, err_code = _with_target(args)
    if err_code is not None or target is None:
        return err_code or console.EXIT_ERROR
    if args.dry_run:
        if not args.file.is_file():
            return _emit_error(args.json, comfyui.ComfyError(f"file not found: {args.file}"))
        stored_name = args.name or args.file.name
        payload = {
            "ok": True,
            "dry_run": True,
            "target": target.name,
            "name": stored_name,
            "subfolder": args.subfolder,
            "type": args.media_type,
            "ref": comfyui.build_node_ref(stored_name, args.subfolder),
        }
        return console.emit_payload(
            args.json,
            payload,
            console.EXIT_OK,
            f"dry run: would upload {args.file} to {target.name} as {payload['ref']}",
        )
    try:
        timeout = _resolve_timeout(args.timeout, target, kind="http", fallback=60.0)
        uploaded = comfyui.upload_file(
            target,
            args.file,
            name=args.name,
            media_type=args.media_type,
            subfolder=args.subfolder,
            overwrite=args.overwrite,
            timeout=timeout,
        )
    except (comfyui.ComfyError, OSError) as exc:
        return _emit_error(args.json, exc)
    payload = {"ok": True, "target": target.name, **uploaded}
    return console.emit_payload(args.json, payload, console.EXIT_OK, uploaded["ref"])


def cmd_discover(args: argparse.Namespace) -> int:
    target, err_code = _with_target(args)
    if err_code is not None or target is None:
        return err_code or console.EXIT_ERROR
    try:
        timeout = _resolve_timeout(args.timeout, target, kind="http", fallback=15.0)
        if args.schema:
            info = comfyui.fetch_node_schema(target, args.schema, timeout=timeout)
            payload = {"ok": True, "target": target.name, "kind": "schema", "node_class": args.schema, "schema": info}
            return console.emit_payload(args.json, payload, console.EXIT_OK, _format_node_schema(args.schema, info))
        kind, items = comfyui.fetch_discovery_list(
            target,
            models_folder=args.folder,
            embeddings=args.embeddings,
            nodes=args.nodes,
            filter_text=args.filter,
            timeout=timeout,
        )
    except comfyui.ComfyError as exc:
        return _emit_error(args.json, exc)
    payload = {"ok": True, "target": target.name, "kind": kind, "items": items}
    return console.emit_payload(args.json, payload, console.EXIT_OK, "\n".join(items))


def _body_bytes(args: argparse.Namespace) -> tuple[bytes | None, str | None]:
    if args.body is not None and args.body_file is not None:
        raise comfyui.ComfyError("use either --body or --body-file, not both")
    if args.body is None and args.body_file is None:
        return None, args.content_type
    raw = (
        sys.stdin.read()
        if args.body_file is not None and str(args.body_file) == "-"
        else args.body_file.read_text(encoding="utf-8")
        if args.body_file is not None
        else args.body
    )
    content_type = args.content_type
    if content_type is None:
        try:
            json.loads(raw)
            content_type = "application/json"
        except json.JSONDecodeError:
            content_type = "text/plain; charset=utf-8"
    return raw.encode("utf-8"), content_type


def cmd_request(args: argparse.Namespace) -> int:
    target, err_code = _with_target(args)
    if err_code is not None or target is None:
        return err_code or console.EXIT_ERROR
    try:
        data, content_type = _body_bytes(args)
    except (comfyui.ComfyError, OSError) as exc:
        return _emit_error(args.json, exc)

    method = args.method.upper()
    if args.dry_run and method != "GET":
        payload = {
            "ok": True,
            "dry_run": True,
            "target": target.name,
            "method": method,
            "path": args.path,
            "content_type": content_type,
            "body_bytes": len(data) if data is not None else 0,
        }
        return console.emit_payload(
            args.json,
            payload,
            console.EXIT_OK,
            f"dry run: would send {method} {args.path} to {target.name} ({payload['body_bytes']} bytes)",
        )

    try:
        timeout = _resolve_timeout(args.timeout, target, kind="http", fallback=30.0)
        status, headers, body = comfyui.request_raw(
            target,
            args.path,
            method=method,
            body=data,
            content_type=content_type,
            timeout=timeout,
        )
    except comfyui.ComfyError as exc:
        return _emit_error(args.json, exc)

    text = body.decode("utf-8", errors="replace")
    parsed: Any = None
    try:
        parsed = json.loads(text) if text.strip() else None
    except json.JSONDecodeError:
        parsed = None
    ok = status < 400
    if args.json:
        console.print_json(
            {
                "ok": ok,
                "target": target.name,
                "status": status,
                "headers": headers,
                "body": parsed if parsed is not None else text,
            }
        )
    else:
        if text:
            print(json.dumps(parsed, indent=2, ensure_ascii=False) if parsed is not None else text)
        if not ok:
            print(f"HTTP {status}", file=sys.stderr)
    return console.EXIT_OK if ok else console.EXIT_ERROR


def cmd_uninstall(args: argparse.Namespace) -> int:
    return uninstall_mod.uninstall(
        SLUG,
        shared_root=args.shared_root,
        yes=bool(args.yes and not args.dry_run),
        as_json=args.json,
    )


def cmd_selftest(_args: argparse.Namespace) -> int:
    import unittest

    suite = unittest.defaultTestLoader.discover(str(SCRIPTS_DIR), pattern="selftest.py")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return console.EXIT_OK if result.wasSuccessful() else console.EXIT_ERROR


def _add_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target", help="target name (env: COMFYUI_TARGET, default: default_target)")
    parser.add_argument("--timeout", type=float, default=None, help="timeout in seconds")


def build_parser() -> console.Parser:
    parser = console.Parser(prog="skill.py", description="Talk to ComfyUI servers over HTTP and WebSocket.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("describe", help=COMMANDS["describe"])
    p.set_defaults(func=cmd_describe)

    p = sub.add_parser("setup", help=COMMANDS["setup"])
    console.add_shared_args(p)
    p.add_argument("--url", help="ComfyUI server base URL")
    p.add_argument("--name", help="target name to write (default: local)")
    p.add_argument("--note", help="short note stored beside the target URL")
    p.add_argument("--header", action="append", default=[], metavar="HEADER=KEY_NAME")
    p.add_argument("--default", action="store_true", help="make this target the default")
    p.add_argument("--remove-target", help="remove a configured target by name")
    p.add_argument("--http-timeout", type=float, default=None)
    p.add_argument("--run-timeout", type=float, default=None)
    p.add_argument("--out-dir", default=None, help="host-shared default output dir (empty string clears; never an Agents/<id>/ path)")
    p.add_argument("--probe-local", action="store_true", help="probe http://127.0.0.1:8188 when --url and COMFYUI_URL are unset")
    p.add_argument("--verify", action="store_true", help="run a live readiness check after writing config")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_setup)

    for name, fn in (("status", cmd_status), ("verify", cmd_verify), ("health", cmd_health)):
        p = sub.add_parser(name, help=COMMANDS[name])
        console.add_shared_args(p)
        _add_target_args(p)
        p.add_argument("--all", action="store_true", help="probe every configured target")
        p.set_defaults(func=fn)

    p = sub.add_parser("gate", help=COMMANDS["gate"])
    console.add_shared_args(p)
    _add_target_args(p)
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_gate)

    p = sub.add_parser("run", help=COMMANDS["run"])
    console.add_shared_args(p)
    _add_target_args(p)
    p.add_argument("workflow", help="path to API workflow JSON (or '-' for stdin)")
    p.add_argument("--no-wait", action="store_true")
    p.add_argument("--out-dir", type=pathlib.Path, default=None)
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("queue", help=COMMANDS["queue"])
    console.add_shared_args(p)
    _add_target_args(p)
    p.add_argument("--interrupt", action="store_true")
    p.add_argument("--cancel", action="append", default=[], metavar="PROMPT_ID")
    p.add_argument("--clear", action="store_true")
    p.add_argument("--free", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_queue)

    p = sub.add_parser("fetch", help=COMMANDS["fetch"])
    console.add_shared_args(p)
    _add_target_args(p)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt-id", help="prompt UUID from /history/{id}")
    src.add_argument("--file", help="file spec such as output/sub/file.png")
    p.add_argument("--out-dir", type=pathlib.Path, default=None)
    p.add_argument("--list-only", action="store_true")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("upload", help=COMMANDS["upload"])
    console.add_shared_args(p)
    _add_target_args(p)
    p.add_argument("file", type=pathlib.Path)
    p.add_argument("--type", dest="media_type", choices=comfyui.VALID_MEDIA_TYPES, default="input")
    p.add_argument("--name", default=None)
    p.add_argument("--subfolder", default="")
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("discover", help=COMMANDS["discover"])
    console.add_shared_args(p)
    _add_target_args(p)
    grp = p.add_mutually_exclusive_group()
    grp.add_argument("--folder", metavar="FOLDER")
    grp.add_argument("--embeddings", action="store_true")
    grp.add_argument("--nodes", action="store_true")
    grp.add_argument("--schema", metavar="NODE_CLASS")
    p.add_argument("--filter", help="keep only items containing this substring")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("request", help=COMMANDS["request"])
    console.add_shared_args(p)
    _add_target_args(p)
    p.add_argument("method")
    p.add_argument("path")
    p.add_argument("--body")
    p.add_argument("--body-file", type=pathlib.Path)
    p.add_argument("--content-type")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_request)

    p = sub.add_parser("uninstall", help=COMMANDS["uninstall"])
    console.add_shared_args(p)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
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
