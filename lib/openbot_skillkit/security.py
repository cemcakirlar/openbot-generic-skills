"""Shared secret detection and line redaction helpers. Stdlib only."""

from __future__ import annotations

import re

PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")

SECRET_PATTERNS = (
    re.compile("gh" + r"[sopru]_[A-Za-z0-9]{20,}"),
    re.compile("github" + r"_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile("AK" + r"IA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    PEM_BEGIN_RE,
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\bauthorization\s*:\s*bearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]{8,}@"),
    re.compile(
        r"(?i)(?<![A-Za-z0-9_])[A-Za-z0-9_-]*(?:api[_-]?key|secret|token|password)\b\s*[:=]\s*(?:[\"'][^\"'\s]{12,}[\"']|[^\s\"'#]{16,})"
    ),
)


def secret_matches(text: str) -> list[str]:
    """Return regex pattern strings matching any credential-like sequence in ``text``."""
    found: list[str] = []
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            found.append(pattern.pattern)
    return found


def _diff_prefix(line: str) -> str:
    if line[:1] in ("+", "-", " ") and not line.startswith("-----"):
        return line[:1]
    return ""


def redact_line(line: str) -> str:
    """Replace a single line (preserving optional unified-diff prefix) if secret-like."""
    for pattern in SECRET_PATTERNS:
        if pattern.search(line):
            return f"{_diff_prefix(line)}[REDACTED: possible credential]"
    return line


def redact_lines(lines: list[str]) -> list[str]:
    """Redact credential patterns and multiline PEM private-key bodies."""
    redacted: list[str] = []
    in_pem = False
    for line in lines:
        prefix = _diff_prefix(line)
        if PEM_BEGIN_RE.search(line):
            redacted.append(f"{prefix}[REDACTED: possible credential]")
            if not PEM_END_RE.search(line):
                in_pem = True
            continue
        if in_pem:
            redacted.append(f"{prefix}[REDACTED: possible credential]")
            if PEM_END_RE.search(line):
                in_pem = False
            continue
        redacted.append(redact_line(line))
    return redacted
