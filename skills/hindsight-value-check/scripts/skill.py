#!/usr/bin/env python3
"""Single entry point for the hindsight-value-check skill.

Common commands: describe, setup, status, gate, verify, uninstall, selftest.
Capability commands: report (audit Hindsight memory quality and cost; supports --json,
--skip-golden, and --dry-run).

Exit codes: 0 ok or ready, 1 error or failed check, 2 setup or answer needed,
3 verification mismatch.
"""

from __future__ import annotations

import datetime as dt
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
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations.hindsight import (  # noqa: E402
    DEFAULT_API_KEY_ENV,
    DEFAULT_URL,
    Api,
    normalise_endpoint,
    optional_api_key,
)

import audit  # noqa: E402
import render  # noqa: E402
import value_config as vc  # noqa: E402

SLUG = "hindsight-value-check"
VERSION = "1.0.0"
SUMMARY = (
    "Run the fixed Hindsight memory quality, cost and stale-fact audit with "
    "golden retrieval questions, freshness traps, stale-claim scanning, "
    "runtime recall audit, mental-model health and token usage."
)
COMMANDS = {
    "describe": "print this skill signature as JSON",
    "setup": "configure Hindsight URL and host sources, verify bank access, create golden file",
    "status": "read-only readiness check with live Hindsight health and bank list",
    "gate": "deterministic wake decision: missing config, ambiguous key or changed files",
    "report": "run the Hindsight audit: report [--since] [--period] [--skip-golden] [--dry-run] [--golden PATH] [--state PATH] [--shared-root PATH] [--json]",
    "verify": "re-check config, Hindsight health and golden questions",
    "uninstall": "list then remove only this skill's managed data folder",
    "selftest": "run the offline end-to-end test suite",
}


def build_describe() -> dict[str, Any]:
    return {
        "name": SLUG,
        "version": VERSION,
        "summary": SUMMARY,
        "kind": "capability",
        "requires_config": True,
        "secret": {
            "config_key": "api_key_env",
            "default": DEFAULT_API_KEY_ENV,
            "required": False,
            "stored_in": "OpenBot vault or process environment",
            "note": "needed only when the Hindsight endpoint requires API auth",
        },
        "config_keys": list(vc.DEFAULTS),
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


def cmd_setup(args: Any) -> int:
    try:
        paths.config_home(args.shared_root)
    except paths.PathError as exc:
        return _shared_root_ask(args, "setup", exc)

    try:
        existing = vc.read_existing(args.shared_root)
    except vc.ConfigProblem as exc:
        payload = {"ok": False, "status": "config_unusable", "error": str(exc)}
        return _payload(args.json, payload, console.EXIT_ERROR, f"error: {exc}")
    values = vc.merged(existing)

    if args.host_record:
        record_path = pathlib.Path(os.path.expanduser(args.host_record))
        if not record_path.is_file():
            payload = {
                "ok": False,
                "status": "invalid_value",
                "field": "host_record",
                "error": f"host record not found at {record_path}",
            }
            return _payload(
                args.json,
                payload,
                console.EXIT_ERROR,
                f"error: host record not found at {record_path}",
            )
        values["host_record"] = str(record_path)
    elif not values.get("host_record"):
        discovered = vc.discover_host_record(
            vc.find_openbot_dir(values), args.shared_root
        )
        if discovered:
            values["host_record"] = discovered

    if args.api_key_env is not None:
        problem = vc.validate_api_key_env(args.api_key_env)
        if problem:
            return _invalid(args, "api_key_env", problem)
        values["api_key_env"] = args.api_key_env
    problem = vc.validate_api_key_env(values.get("api_key_env"))
    if problem:
        return _invalid(args, "api_key_env", problem)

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

    key_name = str(values.get("api_key_env") or DEFAULT_API_KEY_ENV)
    try:
        token, key_status = optional_api_key(key_name)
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

    api = Api(url, token=token)
    try:
        api.health(timeout=3)
        banks = api.bank_ids(timeout=8)
    except net.HttpError as exc:
        if exc.status in (401, 403):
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
                return _payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}")
            payload = {
                "ok": False,
                "status": "auth_failed",
                "hindsight_url": url,
                "api_key": key_status,
                "error": str(exc),
                "next": ["replace the vault key once through openbot.request_api_key; do not loop"],
            }
            return _payload(
                args.json,
                payload,
                console.EXIT_ERROR,
                f"auth failed: {exc}",
            )
        ask = (
            f"what is the Hindsight base URL reachable from this host? ({exc}). "
            "Run: python3 scripts/skill.py setup --url http://<hindsight-host>:8888"
        )
        payload = {
            "ok": False,
            "status": "url_needed",
            "hindsight_url": url,
            "probe_error": str(exc),
            "ask": ask,
            "next": [ask],
        }
        return _payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}")
    except net.NetError as exc:
        ask = (
            f"what is the Hindsight base URL reachable from this host? ({exc}). "
            "Run: python3 scripts/skill.py setup --url http://<hindsight-host>:8888"
        )
        payload = {
            "ok": False,
            "status": "url_needed",
            "hindsight_url": url,
            "probe_error": str(exc),
            "ask": ask,
            "next": [ask],
        }
        return _payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}")

    dry_run = bool(getattr(args, "dry_run", False))
    golden_file = vc.golden_path(args.shared_root)
    if dry_run:
        saved = paths.config_path(SLUG, args.shared_root)
        manifest = paths.manifest_path(SLUG, args.shared_root)
        sources = vc.source_status(values)
        would_write: list[str] = []
        if not saved.is_file() or existing != values:
            would_write.append(str(saved))
        if not manifest.is_file() or would_write:
            would_write.append(str(manifest))
        existing_questions = 0
        golden_needs_write = not golden_file.is_file()
        if golden_file.is_file():
            try:
                loaded_golden = vc.load_golden(golden_file)
                existing_questions = vc.golden_question_count(loaded_golden)
                if any(b not in loaded_golden.get("banks", {}) for b in banks):
                    golden_needs_write = True
            except vc.ConfigProblem:
                existing_questions = 0
        if golden_needs_write:
            would_write.append(str(golden_file))
        payload = {
            "ok": True,
            "dry_run": True,
            "status": "configured",
            "would_write": would_write,
            "config": str(saved),
            "hindsight_url": url,
            "api_key": key_status,
            "host_record": values.get("host_record") or "",
            "banks": banks,
            "golden_questions": str(golden_file),
            "golden_question_count": existing_questions,
            "local_sources": sources,
            "next": "re-run setup without --dry-run to save config and seed golden questions",
        }
        line = (
            f"dry-run: would configure {saved}\n"
            f"hindsight: {url} ({len(banks)} banks: {', '.join(banks) or '-'})\n"
            f"golden: {golden_file} (would create/update for {len(banks)} banks)"
        )
        return _payload(args.json, payload, console.EXIT_OK, line)

    saved = skill_config.save(SLUG, values, args.shared_root)
    vc.write_manifest(args.shared_root)
    golden_file = vc.golden_path(args.shared_root)
    try:
        created, added, questions = vc.ensure_golden(golden_file, banks)
    except (OSError, ValueError) as exc:
        payload = {"ok": False, "status": "error", "error": str(exc)}
        return _payload(args.json, payload, console.EXIT_ERROR, f"error: {exc}")

    sources = vc.source_status(values)
    if questions == 0:
        next_step = (
            "draft the initial golden questions in the file above "
            "(see SKILL.md, First run); the full audit reports no score until then"
        )
    else:
        next_step = "run the report (see SKILL.md, Run)"
    payload = {
        "ok": True,
        "status": "configured",
        "config": str(saved),
        "hindsight_url": url,
        "api_key": key_status,
        "host_record": values.get("host_record") or "",
        "banks": banks,
        "golden_questions": str(golden_file),
        "golden_created": created,
        "golden_banks_added": added,
        "golden_question_count": questions,
        "local_sources": sources,
        "next": next_step,
    }
    source_text = ", ".join(
        f"{key}={'found' if ok else 'missing'}" for key, ok in sources.items()
    )
    golden_note = (
        f", created with {len(banks)} bank entries"
        if created
        else (f", banks added: {', '.join(added)}" if added else "")
    )
    line = (
        f"configured {saved}\n"
        f"hindsight: {url} ({len(banks)} banks: {', '.join(banks) or '-'})\n"
        f"golden: {golden_file} ({questions} questions{golden_note})\n"
        f"local sources: {source_text}\n"
        f"next: {next_step}"
    )
    return _payload(args.json, payload, console.EXIT_OK, line)


def _probe_api(
    args: Any,
    action: str,
    *,
    need_golden: bool = False,
    verify: bool = False,
) -> tuple[dict[str, Any] | None, int]:
    """Return (ready payload, 0) or (None, exit code after emitting error)."""

    def fail(payload: dict[str, Any], code: int, line: str) -> tuple[None, int]:
        if verify:
            payload = {**payload, "status": "not_verified"}
            code = console.EXIT_DIFF
            line = "not verified: " + "; ".join(
                str(item) for item in (payload.get("problems") or [payload.get("error") or line])
            )
        return None, _payload(args.json, payload, code, line)
    try:
        cfg = vc.load_config(args.shared_root)
    except paths.PathError as exc:
        if verify:
            payload = {
                "ok": False,
                "status": "not_verified",
                "problems": [str(exc)],
                "next": [
                    f"pass --shared-root <Shared path> or run: python3 scripts/skill.py {action} --shared-root <Shared path>"
                ],
            }
            return None, _payload(
                args.json, payload, console.EXIT_DIFF, f"not verified: {exc}"
            )
        return None, _shared_root_ask(args, action, exc)
    except vc.ConfigProblem as exc:
        payload = {
            "ok": False,
            "status": "setup_required",
            "problems": [str(exc)],
            "next": [
                "run: python3 scripts/skill.py setup --url <Hindsight base URL>"
            ],
        }
        return fail(payload, console.EXIT_NEEDS_INPUT, f"setup required: {exc}")

    effective = vc.effective_values(cfg)
    try:
        api, key_status = vc.api_from_config(effective)
        api.health(timeout=3)
        banks = api.bank_ids(timeout=8)
    except env.KeyMissing as exc:
        payload = {
            "ok": False,
            "status": "api_key_needed",
            "hindsight_url": effective["hindsight_url"],
            "api_key": exc.status,
            "problems": [str(exc)],
            "next": [
                "save the key in the OpenBot vault or set it in this command's environment"
            ],
        }
        return fail(payload, console.EXIT_NEEDS_INPUT, f"error: {exc}")
    except net.HttpError as exc:
        if exc.status in (401, 403):
            if not key_status.get("present"):
                payload = {
                    "ok": False,
                    "status": "api_key_needed",
                    "hindsight_url": effective["hindsight_url"],
                    "api_key": key_status,
                    "problems": [str(exc)],
                    "next": [
                        f"Hindsight requires API auth; save {effective['api_key_env']} "
                        "in the OpenBot vault or environment"
                    ],
                }
                return fail(payload, console.EXIT_NEEDS_INPUT, f"API key needed: {exc}")
            payload = {
                "ok": False,
                "status": "auth_failed",
                "hindsight_url": effective["hindsight_url"],
                "api_key": key_status,
                "problems": [str(exc)],
                "next": ["replace the vault key once through openbot.request_api_key; do not loop"],
            }
            return fail(payload, console.EXIT_ERROR, f"auth failed: {exc}")
        payload = {
            "ok": False,
            "status": "hindsight_error",
            "hindsight_url": effective["hindsight_url"],
            "problems": [str(exc)],
            "next": ["check Hindsight health and the saved hindsight_url"],
        }
        return fail(payload, console.EXIT_ERROR, f"Hindsight error: {exc}")
    except net.NetError as exc:
        payload = {
            "ok": False,
            "status": "hindsight_unavailable",
            "hindsight_url": effective["hindsight_url"],
            "problems": [str(exc)],
            "next": ["check Hindsight reachability and the saved hindsight_url"],
        }
        return fail(payload, console.EXIT_ERROR, f"Hindsight unavailable: {exc}")

    golden_file = vc.golden_path(args.shared_root)
    golden_count: int | None = None
    if need_golden:
        if not golden_file.is_file():
            payload = {
                "ok": False,
                "status": "golden_questions_needed",
                "hindsight_url": effective["hindsight_url"],
                "banks": banks,
                "golden_questions": str(golden_file),
                "problems": ["golden questions file is missing"],
                "next": [
                    "run setup to create the golden file, then draft the initial questions"
                ],
            }
            return fail(payload, console.EXIT_NEEDS_INPUT, f"golden questions needed: {golden_file}")
        try:
            golden = vc.load_golden(golden_file)
        except vc.ConfigProblem as exc:
            payload = {
                "ok": False,
                "status": "golden_invalid",
                "hindsight_url": effective["hindsight_url"],
                "banks": banks,
                "golden_questions": str(golden_file),
                "problems": [str(exc)],
                "next": ["fix or regenerate the golden questions file"],
            }
            return fail(payload, console.EXIT_ERROR, f"invalid golden file: {exc}")
        golden_count = vc.golden_question_count(golden)
        if golden_count == 0:
            payload = {
                "ok": False,
                "status": "golden_questions_needed",
                "hindsight_url": effective["hindsight_url"],
                "banks": banks,
                "golden_questions": str(golden_file),
                "golden_question_count": 0,
                "problems": ["golden questions file has no questions yet"],
                "next": [
                    "draft the initial golden questions (see SKILL.md, First run), "
                    "or use: python3 scripts/skill.py report --skip-golden"
                ],
            }
            return fail(payload, console.EXIT_NEEDS_INPUT, f"golden questions needed: {golden_file} has no questions yet")

    payload = {
        "ok": True,
        "status": "ready",
        "hindsight_url": effective["hindsight_url"],
        "api_key": key_status,
        "banks": banks,
        "bank_count": len(banks),
        "golden_questions": str(golden_file),
        "local_sources": vc.source_status(effective),
    }
    if golden_count is not None:
        payload["golden_question_count"] = golden_count
    return payload, 0


def cmd_status(args: Any) -> int:
    payload, code = _probe_api(args, "status", need_golden=True)
    if payload is None:
        return code
    line = (
        f"ready: {payload['hindsight_url']} "
        f"({payload['bank_count']} banks, {payload.get('golden_question_count', 0)} golden questions)"
    )
    return _payload(args.json, payload, console.EXIT_OK, line)


def cmd_gate(args: Any) -> int:
    try:
        cfg = vc.load_config(args.shared_root)
    except paths.PathError:
        print(json.dumps({"wakeAgent": True, "reason": "shared_root_needed"}, ensure_ascii=True))
        return console.EXIT_OK
    except vc.ConfigProblem:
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

    effective = vc.effective_values(cfg)
    key_name = str(effective.get("api_key_env") or DEFAULT_API_KEY_ENV)
    key_status = env.api_key_status(key_name)
    blockers: list[str] = []
    if key_status.get("source") == "ambiguous":
        blockers.append("api_key_ambiguous")
    elif key_status.get("source") == "invalid_name":
        blockers.append("api_key_invalid")
    golden_file = vc.golden_path(args.shared_root)
    fp_payload: dict[str, Any] = {
        "skill": SLUG,
        "hindsight_url": effective["hindsight_url"],
        "api_key_env": key_name,
        "key_present": bool(key_status.get("present")),
        "key_source": key_status.get("source"),
        "golden": gates.fingerprint_files([golden_file]),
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


def _report_error(args: Any, status: str, message: str, code: int) -> int:
    if getattr(args, "json", False):
        console.print_json({"ok": False, "status": status, "error": message})
    else:
        print(f"hindsight-value-check: {message}", file=sys.stderr)
    return code


def cmd_report(args: Any) -> int:
    try:
        cfg = vc.load_config(args.shared_root)
    except paths.PathError as exc:
        return _report_error(
            args,
            "shared_root_needed",
            f"{exc}. Run: python3 scripts/skill.py setup --shared-root <Shared path>",
            console.EXIT_NEEDS_INPUT,
        )
    except vc.ConfigProblem as exc:
        return _report_error(
            args,
            "setup_required",
            f"{exc}. Run: python3 scripts/skill.py setup",
            console.EXIT_NEEDS_INPUT,
        )

    effective = vc.effective_values(cfg)
    golden_path = (
        pathlib.Path(args.golden) if args.golden else vc.golden_path(args.shared_root)
    )
    state_path = (
        pathlib.Path(args.state) if args.state else vc.state_path(args.shared_root)
    )
    if not args.skip_golden and not golden_path.is_file():
        return _report_error(
            args,
            "golden_missing",
            "golden questions are missing at "
            f"{golden_path}. Run: python3 scripts/skill.py setup, then create the "
            "initial golden questions (see SKILL.md, First run), or use --skip-golden "
            "for a cost-only snapshot.",
            console.EXIT_NEEDS_INPUT,
        )

    try:
        since = audit.parse_since(args.since)
    except ValueError as exc:
        return _report_error(args, "invalid_value", f"invalid --since value: {exc}", console.EXIT_ERROR)

    try:
        api, _key_status = vc.api_from_config(effective)
    except env.KeyMissing as exc:
        return _report_error(args, "api_key_needed", str(exc), console.EXIT_NEEDS_INPUT)
    except ValueError as exc:
        return _report_error(args, "invalid_value", str(exc), console.EXIT_ERROR)

    try:
        report = audit.collect(
            api,
            effective["openbot_db"],
            effective["opencode_db"],
            effective["grok_sessions"],
            since,
            args.period,
            probe_entries=audit.load_probe_entries(state_path),
        )
        if getattr(args, "dry_run", False):
            report["dry_run"] = True
        if not args.skip_golden:
            try:
                golden = vc.load_golden(golden_path)
            except vc.ConfigProblem as exc:
                return _report_error(args, "invalid_golden", str(exc), console.EXIT_ERROR)
            if vc.golden_question_count(golden) == 0:
                return _report_error(
                    args,
                    "golden_empty",
                    f"golden questions file has no questions yet at {golden_path}. "
                    "Draft the initial golden questions (see SKILL.md, First run), "
                    "or use --skip-golden for a cost-only snapshot.",
                    console.EXIT_NEEDS_INPUT,
                )
            names, sessions = audit.agent_names_and_sessions(effective["openbot_db"])
            bank_ids = list(golden["banks"].keys())
            if getattr(args, "dry_run", False):
                report["planned_golden_probes"] = {
                    "golden_file": str(golden_path),
                    "state_file": str(state_path),
                    "banks": bank_ids,
                    "question_count": vc.golden_question_count(golden),
                }
            else:
                calls_before = audit.recall_call_counts(api, bank_ids)
                golden_result = audit.evaluate_golden(api, golden)
                calls_after = audit.recall_call_counts(api, bank_ids)
                report["quality"] = {
                    "golden_file": str(golden_path),
                    "golden": golden_result,
                    "runtime_audit": audit.audit_runtime_recalls(
                        since,
                        names,
                        sessions,
                        golden,
                        effective["opencode_db"],
                        effective["grok_sessions"],
                    ),
                }
                probe_entry = {
                    "time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    "by_bank": {
                        bank_id: max(0, calls_after.get(bank_id, 0) - calls_before.get(bank_id, 0))
                        for bank_id in bank_ids
                    },
                }
                audit.record_probe_entry(probe_entry, state_path)
                report["golden_probes_this_run"] = sum(probe_entry["by_bank"].values())
    except Exception as exc:
        return _report_error(args, "error", str(exc), console.EXIT_ERROR)

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(render.render(report))
    return console.EXIT_OK


def cmd_verify(args: Any) -> int:
    payload, code = _probe_api(args, "verify", need_golden=True, verify=True)
    if payload is None:
        return code
    verified = {
        "ok": True,
        "status": "verified",
        "hindsight_url": payload["hindsight_url"],
        "api_key": payload["api_key"],
        "banks": payload["banks"],
        "bank_count": payload["bank_count"],
        "golden_questions": payload["golden_questions"],
        "golden_question_count": payload.get("golden_question_count", 0),
        "local_sources": payload.get("local_sources", {}),
    }
    line = (
        f"verified: {payload['hindsight_url']} "
        f"({payload['bank_count']} banks, {payload.get('golden_question_count', 0)} golden questions)"
    )
    return _payload(args.json, verified, console.EXIT_OK, line)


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
    parser = console.Parser(prog="skill.py", description="Hindsight value check skill")
    sub = parser.add_subparsers(dest="command", required=True)

    child = sub.add_parser("describe", help=COMMANDS["describe"])
    child.set_defaults(func=cmd_describe)

    child = sub.add_parser("setup", help=COMMANDS["setup"])
    child.add_argument("--url", help="Hindsight base URL reachable from this host")
    child.add_argument(
        "--api-key-env",
        help="environment or vault key name for optional Hindsight API auth",
    )
    child.add_argument("--host-record", help="path to this host's host.json record")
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

    child = sub.add_parser("report", help=COMMANDS["report"])
    child.add_argument("--since", default="7d", help="runtime log window: 7d, 24h or ISO UTC timestamp")
    child.add_argument("--period", default="7d", help="Hindsight LLM stats period, e.g. 7d or 30d")
    child.add_argument("--golden", default=None, help="path to a golden question set JSON")
    child.add_argument("--state", default=None, help="path to the golden-probe accounting state file")
    child.add_argument("--skip-golden", action="store_true", help="skip golden recall probes and runtime recall audit")
    child.add_argument("--dry-run", action="store_true", help="collect usage stats and preview golden probe plan without firing recalls or writing state")
    child.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    child.set_defaults(func=cmd_report)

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
