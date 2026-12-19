#!/usr/bin/env python3
"""Single entry point for the hindsight-memory skill.

Common commands: describe, setup, status, gate, verify, uninstall, selftest.
The skill has no host config keys: the agent's bank id comes from its
workspace AGENTS.md section named "Hindsight memory". Memory reads and writes
use the Hindsight MCP tools in the agent session; this CLI verifies assignment.

Exit codes: 0 ok or ready, 1 error or failed check, 2 setup or answer needed,
3 verification mismatch.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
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
    gates,
    paths,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations.hindsight import (  # noqa: E402
    EXPECTED_MCP_TOOLS,
    bank_id_problem,
)

SLUG = "hindsight-memory"
VERSION = "1.1.2"
SUMMARY = (
    "Keep an agent's long-term memory in its assigned Hindsight bank, and a fact "
    "every host needs in the shared fleet bank: recall durable context before "
    "replies, retain lasting decisions, facts and lessons, and correct stale entries."
)
COMMANDS = {
    "describe": "print this skill signature as JSON",
    "setup": "verify the workspace AGENTS.md bank assignment and register the skill",
    "status": "read-only check of the AGENTS.md bank assignment",
    "gate": "deterministic wake decision: workspace or bank assignment missing or changed",
    "verify": "re-read AGENTS.md to confirm exactly one valid bank assignment",
    "uninstall": "list then remove only this skill's managed data folder",
    "selftest": "run the offline test suite",
}
SECTION_RE = re.compile(r"^\s*##\s+Hindsight memory\s*$", re.IGNORECASE)
HEADING_RE = re.compile(r"^\s*#{1,6}\s+")
BANK_FIELD_RE = re.compile(
    r"(?i)your\s+bank\s*:\s*\*{0,2}\s*`?([A-Za-z0-9._@-]+)`?"
)
INLINE_BANK_RE = re.compile(
    r"(?i)hindsight\s+memory\s*:\s*.*?your\s+bank\s+is\s+`?([A-Za-z0-9._@-]+)`?"
)


def build_describe() -> dict[str, Any]:
    return {
        "name": SLUG,
        "version": VERSION,
        "summary": SUMMARY,
        "kind": "behavior",
        "requires_config": False,
        "config_keys": [],
        "bank_source": "AGENTS.md",
        "mcp_tools": list(EXPECTED_MCP_TOOLS),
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


def _detect_workspace(explicit: str | None) -> pathlib.Path | None:
    if explicit:
        return pathlib.Path(explicit).expanduser().resolve()
    for folder in HERE.parents:
        if folder.name in (".agents", ".claude") and (folder.parent / "AGENTS.md").is_file():
            return folder.parent
    cwd = pathlib.Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / "AGENTS.md").is_file() and any(
            (candidate / marker).exists() for marker in (".agents", ".claude", ".openbot")
        ):
            return candidate
    for candidate in (cwd, *cwd.parents):
        if (candidate / "AGENTS.md").is_file():
            return candidate
    return None


def _parse_bank_sections(text: str) -> tuple[list[dict[str, Any]], str | None, int | None]:
    lines = text.splitlines()
    sections: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        if SECTION_RE.match(lines[index]):
            bank_id: str | None = None
            bank_line: int | None = None
            cursor = index + 1
            while cursor < len(lines):
                line = lines[cursor]
                if HEADING_RE.match(line):
                    break
                match = BANK_FIELD_RE.search(line)
                if match and bank_id is None:
                    bank_id = match.group(1).rstrip(".,;:")
                    bank_line = cursor + 1
                cursor += 1
            sections.append(
                {"line": index + 1, "bank_id": bank_id, "bank_line": bank_line}
            )
            index = cursor
            continue
        index += 1
    if sections:
        single = sections[0]["bank_id"] if len(sections) == 1 else None
        single_line = sections[0]["bank_line"] if len(sections) == 1 else None
        return sections, single, single_line
    for lineno, line in enumerate(lines, 1):
        match = INLINE_BANK_RE.search(line)
        if match:
            sections.append(
                {
                    "line": lineno,
                    "bank_id": match.group(1).rstrip(".,;:"),
                    "bank_line": lineno,
                }
            )
            break
    single = sections[0]["bank_id"] if sections else None
    single_line = sections[0]["bank_line"] if sections else None
    return sections, single, single_line


def inspect_workspace(
    workspace_arg: str | None,
) -> dict[str, Any]:
    workspace = _detect_workspace(workspace_arg)
    if workspace is None:
        return {
            "ok": False,
            "status": "workspace_needed",
            "workspace": None,
            "agents_file": None,
            "bank_id": None,
            "bank_line": None,
            "section_count": 0,
            "problems": ["agent workspace with AGENTS.md was not found"],
            "ask": (
                "where is the agent workspace whose AGENTS.md assigns the Hindsight bank? "
                "Run with --workspace <workspace path>"
            ),
            "next": ["run with --workspace <workspace path>"],
        }
    agents_file = workspace / "AGENTS.md"
    base = {
        "ok": False,
        "status": "agents_file_missing",
        "workspace": str(workspace),
        "agents_file": str(agents_file),
        "bank_id": None,
        "bank_line": None,
        "section_count": 0,
        "problems": [f"AGENTS.md not found at {agents_file}"],
        "ask": f"is {workspace} the agent workspace? pass --workspace <workspace path>",
        "next": ["pass the agent workspace path with --workspace <workspace path>"],
    }
    if not agents_file.is_file():
        return base
    try:
        text = agents_file.read_text(encoding="utf-8")
    except OSError as exc:
        return {
            **base,
            "status": "agents_file_unreadable",
            "problems": [f"AGENTS.md could not be read: {exc}"],
        }
    sections, bank_id, bank_line = _parse_bank_sections(text)
    count = len(sections)
    base["section_count"] = count
    base["bank_line"] = bank_line
    if count == 0:
        return {
            **base,
            "status": "enrollment_required",
            "problems": ["AGENTS.md has no '## Hindsight memory' section with a bank id"],
            "ask": (
                "assign a Hindsight bank in this agent's AGENTS.md, for example with the "
                "hindsight-setup skill"
            ),
            "next": [
                "ask the owner/operator to enroll this agent with hindsight-setup "
                "(or add a '## Hindsight memory' section with '- **Your bank:** `<agent>@<host>`')"
            ],
        }
    if count > 1:
        return {
            **base,
            "status": "bank_ambiguous",
            "problems": [f"AGENTS.md has {count} '## Hindsight memory' sections; expected exactly one"],
            "next": ["keep exactly one Hindsight memory section in AGENTS.md"],
        }
    if not bank_id:
        return {
            **base,
            "status": "bank_missing",
            "problems": ["the Hindsight memory section has no 'Your bank:' value"],
            "next": ["set '- **Your bank:** `<agent>@<host>`' in the Hindsight memory section"],
        }
    if bank_id == "fleet":
        return {
            **base,
            "status": "bank_invalid",
            "bank_id": bank_id,
            "problems": ["fleet is the shared bank, not this agent's own bank"],
            "next": ["assign the agent's own <agent>@<host> bank; keep fleet for shared facts"],
        }
    problem = bank_id_problem(bank_id)
    if problem:
        return {
            **base,
            "status": "bank_invalid",
            "bank_id": bank_id,
            "problems": [problem],
            "next": ["use lowercase ASCII <agent>@<host> as the bank id"],
        }
    return {
        "ok": True,
        "status": "enrolled",
        "workspace": str(workspace),
        "agents_file": str(agents_file),
        "bank_id": bank_id,
        "bank_line": bank_line,
        "section_count": count,
        "problems": [],
        "next": [],
    }


def cmd_status(args: Any) -> int:
    payload = inspect_workspace(args.workspace)
    if payload["ok"]:
        line = f"enrolled: {payload['bank_id']} at {payload['agents_file']}"
        return console.emit_payload(args.json, payload, console.EXIT_OK, line)
    code = (
        console.EXIT_NEEDS_INPUT
        if payload["status"]
        in ("workspace_needed", "agents_file_missing", "agents_file_unreadable", "enrollment_required")
        else console.EXIT_ERROR
    )
    line = f"{payload['status']}: " + "; ".join(payload.get("problems") or [])
    if payload.get("ask"):
        line = f"ASK: {payload['ask']}"
    return console.emit_payload(args.json, payload, code, line)


def cmd_setup(args: Any) -> int:
    try:
        paths.config_home(args.shared_root)
    except paths.PathError as exc:
        ask = (
            f"where is this host's Shared folder? ({exc}). "
            "Run: python3 scripts/skill.py setup --shared-root <Shared path>"
        )
        payload = {"ok": False, "status": "shared_root_needed", "ask": ask, "error": str(exc)}
        return console.emit_payload(args.json, payload, console.EXIT_NEEDS_INPUT, f"ASK: {ask}")
    payload = inspect_workspace(args.workspace)
    if not payload["ok"] and payload["status"] in ("workspace_needed", "agents_file_missing", "agents_file_unreadable"):
        line = f"ASK: {payload.get('ask')}"
        return console.emit_payload(args.json, payload, console.EXIT_NEEDS_INPUT, line)
    dry_run = bool(getattr(args, "dry_run", False))
    manifest_path = paths.manifest_path(SLUG, args.shared_root)
    if payload["ok"]:
        if dry_run:
            payload["dry_run"] = True
            payload["would_write"] = [] if manifest_path.is_file() else [str(manifest_path)]
            payload["manifest"] = str(manifest_path)
            payload["configured"] = True
            line = f"dry-run: would enroll: {payload['bank_id']} at {payload['agents_file']}"
        else:
            manifest = skill_config.write_manifest(
                SLUG,
                owned=("state", "temp"),
                routine_patterns=(SLUG,),
                shared_root=args.shared_root,
            )
            payload["manifest"] = str(manifest)
            payload["configured"] = True
            line = f"enrolled: {payload['bank_id']} at {payload['agents_file']}"
        return console.emit_payload(args.json, payload, console.EXIT_OK, line)
    if dry_run:
        payload["dry_run"] = True
        payload["would_write"] = []
    payload["configured"] = False
    code = console.EXIT_NEEDS_INPUT if payload["status"] == "enrollment_required" else console.EXIT_ERROR
    if payload.get("ask"):
        line = f"ASK: {payload['ask']}"
    else:
        line = f"{payload['status']}: " + "; ".join(payload.get("problems") or [])
    return console.emit_payload(args.json, payload, code, line)


def cmd_verify(args: Any) -> int:
    payload = inspect_workspace(args.workspace)
    if payload["ok"]:
        verified = {
            "ok": True,
            "status": "verified",
            "workspace": payload["workspace"],
            "agents_file": payload["agents_file"],
            "bank_id": payload["bank_id"],
            "bank_line": payload["bank_line"],
            "section_count": 1,
            "problems": [],
        }
        line = f"verified: bank {payload['bank_id']} at {payload['agents_file']}:{payload['bank_line']}"
        return console.emit_payload(args.json, verified, console.EXIT_OK, line)
    failed = {
        "ok": False,
        "status": "not_verified",
        "workspace": payload.get("workspace"),
        "agents_file": payload.get("agents_file"),
        "bank_id": payload.get("bank_id"),
        "problems": payload.get("problems") or [payload["status"]],
        "next": payload.get("next") or [],
    }
    return console.emit_payload(
        args.json,
        failed,
        console.EXIT_DIFF,
        "not verified: " + "; ".join(failed["problems"]),
    )


def cmd_gate(args: Any) -> int:
    try:
        paths.config_home(args.shared_root)
    except paths.PathError:
        print(json.dumps({"wakeAgent": True, "reason": "shared_root_needed"}, ensure_ascii=True))
        return console.EXIT_OK
    payload = inspect_workspace(args.workspace)
    blockers: list[str] = []
    if not payload["ok"]:
        mapping = {
            "workspace_needed": "workspace_needed",
            "agents_file_missing": "agents_file_missing",
            "agents_file_unreadable": "agents_file_unreadable",
            "enrollment_required": "bank_missing",
            "bank_missing": "bank_missing",
            "bank_ambiguous": "bank_ambiguous",
            "bank_invalid": "bank_invalid",
        }
        blockers.append(mapping.get(payload["status"], payload["status"]))
    agents_file = payload.get("agents_file")
    fingerprint_payload: dict[str, Any] = {
        "skill": SLUG,
        "workspace": payload.get("workspace"),
        "agents_file": agents_file,
        "bank_id": payload.get("bank_id"),
        "agents_fingerprint": (
            gates.fingerprint_files([agents_file]) if agents_file else None
        ),
    }
    gates.run_gate(
        SLUG,
        "gate",
        fingerprint_value=gates.fingerprint(fingerprint_payload),
        blockers=blockers,
        force=args.force,
        read_only=args.dry_run,
        shared_root=args.shared_root,
        detail={
            "workspace": payload.get("workspace"),
            "bank_id": payload.get("bank_id"),
            "status": payload["status"],
        },
    )
    return console.EXIT_OK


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


def _add_common(child: console.Parser, *, workspace: bool = True, json_flag: bool = True) -> None:
    if workspace:
        child.add_argument(
            "--workspace",
            help="agent workspace holding AGENTS.md and .agents/.claude/.openbot",
        )
    child.add_argument("--shared-root", help="the host's Shared folder holding openbot-config")
    if json_flag:
        child.add_argument("--json", action="store_true")


def build_parser() -> console.Parser:
    parser = console.Parser(prog="skill.py", description="Hindsight memory skill")
    sub = parser.add_subparsers(dest="command", required=True)

    child = sub.add_parser("describe", help=COMMANDS["describe"])
    child.set_defaults(func=cmd_describe)

    child = sub.add_parser("setup", help=COMMANDS["setup"])
    _add_common(child)
    child.add_argument("--dry-run", action="store_true", help="preview setup without writing files")
    child.set_defaults(func=cmd_setup)

    child = sub.add_parser("status", help=COMMANDS["status"])
    _add_common(child)
    child.set_defaults(func=cmd_status)

    child = sub.add_parser("gate", help=COMMANDS["gate"])
    _add_common(child, json_flag=False)
    child.add_argument("--force", action="store_true", help="wake once regardless of state")
    child.add_argument(
        "--dry-run",
        action="store_true",
        help="report the decision without updating state",
    )
    child.set_defaults(func=cmd_gate)

    child = sub.add_parser("verify", help=COMMANDS["verify"])
    _add_common(child)
    child.set_defaults(func=cmd_verify)

    child = sub.add_parser("uninstall", help=COMMANDS["uninstall"])
    mode = child.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true", help="delete the managed data folder")
    mode.add_argument("--dry-run", action="store_true", help="list files only (default)")
    _add_common(child, workspace=False)
    child.set_defaults(func=cmd_uninstall)

    child = sub.add_parser("selftest", help=COMMANDS["selftest"])
    child.set_defaults(func=cmd_selftest)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    console.configure_stdio()
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(raw)
    return audit.run_audited(SLUG, args, raw)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
