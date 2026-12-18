#!/usr/bin/env python3
"""Genericness and portability gate for openbot-generic-skills.

Finds host-specific data in repository files: concrete repository URLs,
personal email addresses, absolute or machine-specific paths, OS-only shell
snippets, credentials, private network addresses, OpenBot identifiers and
values copied from the host's repo config. Placeholders such as <repo-url>,
<Shared>, example.test domains and 127.0.0.1 loopback addresses are allowed.

Run from the repository root:
    python3 bootstrap.py doctor [--json]
Exit codes: 0 clean, 1 findings or broken fixtures.
"""

from __future__ import annotations

import ipaddress
import os
import pathlib
import re
import subprocess
import urllib.parse
from typing import Any, Sequence

REPO_SLUG = "openbot-generic-skills"
STANDARD_REPO_PATH = "developer/openbot-generic-skills"
CONTAINER_TEMPLATE_RE = re.compile(r"^skills/[a-z0-9-]+/templates/docker/[^/]+$")
CONTAINER_TEMPLATE_IGNORED_RULES = frozenset({"absolute_path", "os_only_command"})
FIXTURE_PATH = "tests/doctor.fixtures"
MAX_TEXT_BYTES = 1_000_000
SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    "node_modules",
}

ALLOWED_HOSTS = ("localhost", "example.com", "example.org", "example.net")
ALLOWED_HOST_SUFFIXES = (
    ".localhost",
    ".example.com",
    ".example.org",
    ".example.net",
    ".example",
    ".test",
    ".invalid",
)
CODE_HOSTS = (
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "codeberg.org",
    "gitea.com",
    "git.sr.ht",
)

URL_RE = re.compile(r"\b(?:https?|ssh|git)://[^\s'\"<>()\[\]{}`]+")
SCP_RE = re.compile(r"\b[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:[^\s'\"<>]+")
EMAIL_RE = re.compile(
    r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
)

WINDOWS_PATH_RE = re.compile(r"(?<!\w)([A-Za-z]:[\\/][^\s`'\")\]]*)")
UNC_PATH_RE = re.compile(r"(\\\\[A-Za-z0-9._$-]+\\[^\s`'\")\]]*)")
UNIX_PATH_RE = re.compile(
    r"(?<![\w./\\~%$*?])(/[A-Za-z0-9._~%$-][^\s`'\")\]]*)"
)
TEMP_PATH_RE = re.compile(
    r"/(?:" + "|".join(("tmp", "var/" + "tmp", "private/" + "tmp")) + r")\b"
)
LEGACY_PATTERNS = [
    (
        re.compile(r"[^\s`'\"()<>]*\.config[/\\]openbot-skills[^\s`'\"()\]]*"),
        "legacy per-user skill folder; use <Shared>/openbot-config",
    ),
    (
        re.compile(
            r"[^\s`'\"()<>]*\.local[/\\]state[/\\]openbot-skills[^\s`'\"()\]]*"
        ),
        "legacy per-user skill state folder; use <Shared>/openbot-config",
    ),
    (
        re.compile(
            r"openbot-config[/\\](?:config[/\\]|state[/\\]|temp[/\\]|directives\.md)"
        ),
        "retired flat openbot-config layout; use openbot-config/skills/<slug>/ or host/",
    ),
]
PATH_PATTERNS = [
    (WINDOWS_PATH_RE, "Windows drive path"),
    (UNC_PATH_RE, "UNC path"),
    (UNIX_PATH_RE, "absolute path"),
]
ROOTS = {
    "usr",
    "etc",
    "var",
    "opt",
    "srv",
    "mnt",
    "media",
    "home",
    "root",
    "tmp",
    "private",
    "Users",
    "Volumes",
    "data",
    "dev",
    "proc",
    "sys",
    "run",
    "boot",
    "lib",
    "lib64",
    "snap",
    "nix",
    "bin",
    "sbin",
    "System",
    "Library",
    "Applications",
    "app",
    "workspace",
}
PATTERN_META = re.compile(r"[\\^$\[\]()*+?{}|]")
ROUTE_PREFIX = re.compile(r"(?i)\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+$")
ENV_PREFIX = re.compile(r"^(\$[A-Za-z_][A-Za-z0-9_]*|%[A-Za-z_][A-Za-z0-9_]*%)")

COMMAND_PATTERNS = [
    (re.compile(r"\bTZ=\S"), "TZ= prefix is POSIX only; set the zone in config"),
    (
        re.compile(r"\bexport\s+[A-Za-z_][A-Za-z0-9_]*="),
        "export NAME= is POSIX only; read the value from config",
    ),
    (
        re.compile(r"\bchmod\s+[0-7ugoaxX+][0-7ugoaxX+t]*\s"),
        "chmod is POSIX only; call Python instead",
    ),
    (
        re.compile(r"\bbash\s+\S+\.sh\b"),
        "bash is POSIX only; run the script with python3",
    ),
    (
        re.compile(r"\bsetsid\b|\bnohup\b"),
        "setsid/nohup are POSIX only; start the job from Python",
    ),
]
OS_LINE = re.compile(
    r"(?i)\b(linux|windows|macos|os x|unix|posix|platform|optional|"
    r"elsewhere|host's python)\b"
)

SECRET_PATTERNS = [
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "possible GitHub token"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "possible GitHub fine-grained token"),
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "possible API key"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "possible AWS access key"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "possible Slack token"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "possible private key"),
]
INLINE_CREDENTIAL_RE = re.compile(
    r"(?i)\b(?:api[_-]?key|secret|token|password)\b\s*[:=]\s*[\"']([^\"'\s]{16,})[\"']"
)
FAKE_VALUE_MARKERS = (
    "test",
    "fake",
    "example",
    "dummy",
    "sample",
    "placeholder",
    "selftest",
    "secret",
    "token",
    "password",
    "redacted",
)

PRIVATE_ADDRESS_PATTERNS = [
    (
        re.compile(r"(?<![\d.])192\.168\.\d{1,3}\.\d{1,3}(?![\d.])"),
        "private network address",
    ),
    (
        re.compile(r"(?<![\d.])10\.\d{1,3}\.\d{1,3}\.\d{1,3}(?![\d.])"),
        "private network address",
    ),
    (
        re.compile(
            r"(?<![\d.])172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}(?![\d.])"
        ),
        "private network address",
    ),
    (
        re.compile(
            r"(?<![\d.])100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}(?![\d.])"
        ),
        "tailnet address",
    ),
]
UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
OPENBOT_ID_RE = re.compile(
    r"\b(?:agent|local-skill|chat|session)-[0-9a-f]{8,}\b"
)

FIXTURE_LINE_RE = re.compile(r"^expect\s+([vx])\s+(.+?)\s*$")
ALLOWED_SHEBANG_RE = re.compile(r"^#!\s*/\S+/env\s+\S+")


def _is_example_host(host: str) -> bool:
    host = host.strip().rstrip(".").lower()
    if not host:
        return False
    if host in ALLOWED_HOSTS:
        return True
    if any(host.endswith(suffix) for suffix in ALLOWED_HOST_SUFFIXES):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_code_host(host: str) -> bool:
    host = host.strip().rstrip(".").lower()
    return any(host == item or host.endswith("." + item) for item in CODE_HOSTS)


def _url_finding(token: str, prefix: str) -> tuple[str, str] | None:
    try:
        parts = urllib.parse.urlsplit(token)
    except ValueError:
        return ("url", "malformed URL; use a placeholder or an example.test domain")
    host = (parts.hostname or "").rstrip(".").lower()
    if _is_example_host(host):
        return None
    if parts.scheme in ("ssh", "git"):
        return (
            "repo_url",
            "concrete git remote URL; use <repo-url> placeholder or host config",
        )
    if parts.username is not None or parts.password is not None:
        return (
            "url_credentials",
            "URL contains credentials; store secrets in the vault or environment",
        )
    if _is_code_host(host) or parts.path.lower().endswith(".git"):
        return (
            "repo_url",
            "concrete repository URL; use <repo-url> placeholder or host config",
        )
    if re.search(r"\bgit\s+(?:clone|remote\s+add)\b", prefix):
        return (
            "repo_url",
            "concrete repository URL in a git command; use <repo-url> placeholder or host config",
        )
    return None


def host_config_candidates(repo_config: dict[str, str]) -> list[str]:
    """Strings from host config that must never appear in tracked files."""
    out: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        value = value.strip().rstrip("/")
        if (
            len(value) < 6
            or "<" in value
            or ">" in value
            or any(ch.isspace() for ch in value)
        ):
            return
        key = value.casefold()
        if key in seen:
            return
        seen.add(key)
        out.append(value)

    url = repo_config.get("repo_url")
    if isinstance(url, str) and url.strip():
        cleaned = url.strip()
        add(cleaned)
        bare = cleaned[:-4] if cleaned.lower().endswith(".git") else cleaned
        add(bare)
        try:
            parts = urllib.parse.urlsplit(cleaned)
        except ValueError:
            parts = None
        if parts is not None and parts.scheme in ("http", "https", "ssh", "git"):
            host = parts.hostname or ""
            if parts.port is not None:
                host += f":{parts.port}"
            path = parts.path.lstrip("/")
            if path.lower().endswith(".git"):
                path = path[:-4]
            if host and path:
                add(f"{host}/{path}")
            if "/" in path:
                add(path)
        elif "@" in cleaned and ":" in cleaned:
            host_part, _sep, path = cleaned.partition(":")
            host = host_part.split("@", 1)[-1]
            path = path.lstrip("/")
            if path.lower().endswith(".git"):
                path = path[:-4]
            if host and path:
                add(f"{host}/{path}")
            if "/" in path:
                add(path)

    repo_path = repo_config.get("repo_path")
    if isinstance(repo_path, str) and repo_path.strip():
        cleaned_path = repo_path.strip().replace("\\", "/")
        if cleaned_path.casefold() != STANDARD_REPO_PATH.casefold():
            add(cleaned_path)
    return out


def line_findings(
    line: str,
    *,
    host_values: Sequence[str] = (),
) -> list[tuple[str, str]]:
    """Return (rule, message) findings for one line of text."""
    findings: list[tuple[str, str]] = []

    if host_values:
        folded = line.casefold()
        for candidate in host_values:
            if candidate and candidate.casefold() in folded:
                findings.append(
                    (
                        "host_config_leak",
                        "matches host config repository data; keep host-specific values out of repository files",
                    )
                )
                break

    chars = list(line)
    for match in URL_RE.finditer(line):
        token = match.group(0).rstrip(".,;:")
        end = match.start() + len(token)
        for index in range(match.start(), end):
            chars[index] = " "
        found = _url_finding(token, line[: match.start()])
        if found is not None:
            findings.append(found)

    masked = "".join(chars)
    scp_chars = list(masked)
    for match in SCP_RE.finditer(masked):
        token = match.group(0).rstrip(".,;:")
        end = match.start() + len(token)
        for index in range(match.start(), end):
            scp_chars[index] = " "
        host = token.split("@", 1)[1].split(":", 1)[0]
        if not _is_example_host(host):
            findings.append(
                (
                    "repo_url",
                    "concrete git remote address; use <repo-url> placeholder or host config",
                )
            )
    masked = "".join(scp_chars)

    for match in EMAIL_RE.finditer(masked):
        address = match.group(0)
        domain = address.rpartition("@")[2]
        if not _is_example_host(domain):
            findings.append(
                (
                    "email",
                    "email address found; use an example.test placeholder or remove it",
                )
            )
            break

    if line.lstrip().startswith("#!"):
        if not ALLOWED_SHEBANG_RE.match(line):
            findings.append(
                ("absolute_path", "shebang must use env to find the interpreter")
            )
        shebang = True
    else:
        shebang = False

    if not shebang:
        for pattern, message in LEGACY_PATTERNS:
            if pattern.search(masked):
                findings.append(("legacy_path", message))
                break
        if TEMP_PATH_RE.search(masked):
            findings.append(
                (
                    "temp_path",
                    "temporary path is POSIX only; use tempfile inside scripts",
                )
            )
        for pattern, label in PATH_PATTERNS:
            for match in pattern.finditer(masked):
                token = match.group(1).rstrip(".,;:")
                if label == "UNC path" and token.count("\\\\") >= 2:
                    continue
                if token.startswith("~") or ENV_PREFIX.match(token):
                    continue
                if label == "absolute path":
                    if PATTERN_META.search(token):
                        continue
                    first = token.split("/")[1] if token.count("/") >= 1 else ""
                    if first not in ROOTS:
                        continue
                    if ROUTE_PREFIX.search(masked[: match.start()][-10:]):
                        continue
                findings.append(
                    (
                        "absolute_path",
                        f"{label}; keep it relative, start it with ~, or read it from config",
                    )
                )

    for pattern, message in COMMAND_PATTERNS:
        if pattern.search(masked) and not OS_LINE.search(line):
            findings.append(("os_only_command", message))
            break

    for pattern, message in SECRET_PATTERNS:
        if pattern.search(line):
            findings.append(("secret", message))
            break
    else:
        credential = INLINE_CREDENTIAL_RE.search(line)
        if credential is not None:
            value = credential.group(1).casefold()
            if not any(marker in value for marker in FAKE_VALUE_MARKERS):
                findings.append(
                    (
                        "secret",
                        "inline credential-looking value; read it from environment or vault",
                    )
                )

    for pattern, label in PRIVATE_ADDRESS_PATTERNS:
        if pattern.search(line):
            findings.append(("private_address", label))
            break

    if UUID_RE.search(line) or OPENBOT_ID_RE.search(line):
        findings.append(
            (
                "openbot_identifier",
                "identifier looks like an agent, chat or session id; remove host data",
            )
        )

    return findings


def _repository_files(root: pathlib.Path) -> list[str]:
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is not None and proc.returncode == 0:
        names = proc.stdout.decode("utf-8", "surrogateescape").split("\0")
        return sorted({name for name in names if name})

    out: list[str] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        for filename in sorted(filenames):
            path = pathlib.Path(current) / filename
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                continue
            out.append(rel)
    return sorted(out)


def _check_fixture_suite(root: pathlib.Path) -> tuple[int, list[dict[str, Any]]]:
    path = root / FIXTURE_PATH
    failures: list[dict[str, Any]] = []
    if not path.is_file():
        return 0, [
            {
                "file": FIXTURE_PATH,
                "line": 0,
                "message": "fixture file is missing; the gate has no cases to prove itself against",
            }
        ]
    checked = 0
    seen_pass = False
    seen_fail = False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return 0, [
            {
                "file": FIXTURE_PATH,
                "line": 0,
                "message": f"fixture file could not be read: {exc}",
            }
        ]
    for lineno, raw in enumerate(lines, 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = FIXTURE_LINE_RE.match(raw)
        if match is None:
            failures.append(
                {
                    "file": FIXTURE_PATH,
                    "line": lineno,
                    "message": "not an `expect v|x <text>` line",
                }
            )
            continue
        expect, sample = match.groups()
        checked += 1
        if expect == "v":
            seen_pass = True
        else:
            seen_fail = True
        found = line_findings(sample)
        if expect == "v" and found:
            failures.append(
                {
                    "file": FIXTURE_PATH,
                    "line": lineno,
                    "message": f"must pass but was flagged as {found[0][0]}",
                }
            )
        elif expect == "x" and not found:
            failures.append(
                {
                    "file": FIXTURE_PATH,
                    "line": lineno,
                    "message": "must fail but passed",
                }
            )
    if not seen_pass or not seen_fail:
        failures.append(
            {
                "file": FIXTURE_PATH,
                "line": 0,
                "message": "fixture suite needs at least one v case and one x case",
            }
        )
    return checked, failures


def check_repository(
    repo_root: str | os.PathLike[str],
    *,
    repo_config: dict[str, str] | None = None,
) -> dict[str, Any]:
    root = pathlib.Path(repo_root)
    host_values = host_config_candidates(repo_config or {})
    findings: list[dict[str, Any]] = []
    checked_files = 0
    for rel in _repository_files(root):
        if rel == FIXTURE_PATH:
            continue
        path = root / rel
        try:
            if not path.is_file():
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if len(data) > MAX_TEXT_BYTES or b"\0" in data:
            continue
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        checked_files += 1
        ignored_rules = (
            CONTAINER_TEMPLATE_IGNORED_RULES
            if CONTAINER_TEMPLATE_RE.match(rel)
            else frozenset()
        )
        for lineno, line in enumerate(content.splitlines(), 1):
            for rule, message in line_findings(line, host_values=host_values):
                if rule in ignored_rules:
                    continue
                findings.append(
                    {
                        "file": rel,
                        "line": lineno,
                        "rule": rule,
                        "message": message,
                    }
                )

    fixtures_checked, fixture_failures = _check_fixture_suite(root)
    ok = not findings and not fixture_failures
    host_checked = bool(host_values)
    host_note = "checked" if host_checked else "skipped (no host config)"
    if ok:
        summary = (
            f"clean: {checked_files} file(s) and {fixtures_checked} fixture case(s) "
            f"passed genericness checks; host config leak check: {host_note}"
        )
    else:
        summary = (
            f"failed: {len(findings)} finding(s) and "
            f"{len(fixture_failures)} fixture failure(s)"
        )
    return {
        "ok": ok,
        "status": "clean" if ok else "failed",
        "name": REPO_SLUG,
        "files_checked": checked_files,
        "fixtures_checked": fixtures_checked,
        "host_config_checked": host_checked,
        "findings": findings,
        "fixture_failures": fixture_failures,
        "summary": summary,
        "next": []
        if ok
        else ["remove the flagged host-specific data and run: python3 bootstrap.py doctor"],
    }


def render_text(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    for finding in payload.get("findings") or []:
        lines.append(
            f"FAIL  {finding['file']}:{finding['line']}: "
            f"{finding['rule']} - {finding['message']}"
        )
    for failure in payload.get("fixture_failures") or []:
        if failure.get("line"):
            where = f"{failure['file']}:{failure['line']}"
        else:
            where = str(failure["file"])
        lines.append(f"FAIL  {where}: fixture - {failure['message']}")
    lines.append(str(payload.get("summary") or ""))
    return "\n".join(lines)
