"""Redact secrets and personal data before any text reaches a model, and
scrub anything that would be posted back to GitHub.

Pattern matching, not AI (README §6.5, ADR-0003):
- known formats: provider key prefixes, private-key blocks, connection strings
- suspicious assignments: password / secret / token / api_key = "<value>"
- personal data: emails, SSN-shaped numbers, card numbers that pass the Luhn check

Each match is replaced with a typed placeholder like ``[REDACTED:aws_access_key]``.
Only the type, file and line of each hit are kept, never the value, so logs
and findings can't leak what was removed.

Limitation: secrets in unknown formats can slip through. This is one layer of
several (Claude Code/Cursor ignore rules, pre-commit gitleaks, GitHub push
protection, then this).
"""

import re
from collections import Counter
from dataclasses import dataclass, field

# (type, pattern, is_secret). Order matters: specific formats before generic ones.
_PATTERNS: list[tuple[str, re.Pattern[str], bool]] = [
    ("private_key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"), True),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), True),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"), True),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"), True),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}"), True),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}"), True),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), True),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), True),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), True),
    ("connection_string_password", re.compile(
        r"(?<=[a-z]://)[^\s:/@'\"]+:[^\s@/'\"]+(?=@)", re.IGNORECASE), True),
    # Generic: key-ish name, then = or :, then a quoted value of 8+ characters.
    ("hardcoded_credential", re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
        r"client[_-]?secret|auth)[A-Za-z0-9_]*\s*[:=]\s*['\"]"
        r"(?P<value>(?!\[REDACTED)[^'\"\s]{8,})['\"]"), True),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), False),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), False),
    ("card_number", re.compile(r"\b\d(?:[ \-]?\d){12,18}\b"), False),
]


def _luhn_ok(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


@dataclass(frozen=True)
class Hit:
    """One redaction: what kind, and where. Never the value."""

    kind: str
    is_secret: bool
    file: str = ""
    line: int | None = None


@dataclass
class RedactionResult:
    text: str
    hits: list[Hit] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        """Redactions by type, e.g. {"stripe_key": 1, "email": 2}. Safe to log."""
        return dict(Counter(h.kind for h in self.hits))


def redact_text(text: str, file: str = "", line: int | None = None) -> RedactionResult:
    """Replace every secret or personal-data match in ``text`` with a placeholder."""
    hits: list[Hit] = []
    for kind, pattern, is_secret in _PATTERNS:

        def _replace(m: re.Match[str], kind: str = kind, is_secret: bool = is_secret) -> str:
            if kind == "card_number" and not _luhn_ok(m.group(0)):
                return m.group(0)
            hits.append(Hit(kind, is_secret, file, line))
            placeholder = f"[REDACTED:{kind}]"
            if "value" in (m.groupdict() or {}):
                start, end = m.span("value")
                whole_start = m.start()
                return m.group(0)[: start - whole_start] + placeholder + m.group(0)[end - whole_start:]
            return placeholder

        text = pattern.sub(_replace, text)
    return RedactionResult(text, hits)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def redact_patch(filename: str, patch: str) -> RedactionResult:
    """Redact a unified-diff patch line by line.

    Records the new-file line number of each hit, so findings can point at the
    exact line. Private-key blocks span many lines, so every line from BEGIN
    to END is replaced, keeping the diff's +/-/space prefix so the patch still
    reads as a diff.
    """
    out_lines: list[str] = []
    hits: list[Hit] = []
    new_line: int | None = None
    in_key_block = False
    for raw in patch.split("\n"):
        hunk = _HUNK.match(raw)
        if hunk:
            new_line = int(hunk.group(1))
            out_lines.append(raw)
            continue
        prefix, body = raw[:1], raw[1:]
        current = new_line if prefix in ("+", " ") else None

        if in_key_block or _KEY_BEGIN.search(body):
            if not in_key_block:
                hits.append(Hit("private_key", True, filename, current))
            in_key_block = not _KEY_END.search(body)
            out_lines.append(prefix + "[REDACTED:private_key]")
        else:
            result = redact_text(raw, file=filename, line=current)
            out_lines.append(result.text)
            hits.extend(result.hits)

        if new_line is not None and prefix in ("+", " "):
            new_line += 1
    return RedactionResult("\n".join(out_lines), hits)


def secret_findings(hits: list[Hit]) -> list[dict[str, object]]:
    """Turn secret hits into review findings, without the value.

    These come from the guardrails, not the model, so a secret is reported
    reliably even if the model misses it, and the value is never repeated.
    One finding per file + line + type.
    """
    seen: set[tuple[str, int | None, str]] = set()
    findings: list[dict[str, object]] = []
    for h in hits:
        key = (h.file, h.line, h.kind)
        if not h.is_secret or key in seen:
            continue
        seen.add(key)
        findings.append({
            "file": h.file,
            "line": h.line,
            "severity": "high",
            "category": "security",
            "title": f"Hardcoded secret ({h.kind.replace('_', ' ')})",
            "detail": (
                "A value matching a known secret pattern was found in this change. "
                "The value has been withheld from the model and from this comment. "
                "If it is real, treat it as exposed: rotate it now."
            ),
            "suggestion": "Remove it from the code and load it at runtime from a secret "
                          "manager (e.g. Azure Key Vault) or an environment variable.",
            "confidence": 1.0,
            "source": "guardrails",
        })
    return findings


_SECRET_TOPIC = re.compile(
    r"(?i)(secret|api[\s_-]?key|credential|password|passwd|token|private[\s_-]?key|"
    r"access[\s_-]?key|hard[\s-]?coded\s+key|redacted)"
)


def drop_duplicate_secret_findings(
    model_findings: list[dict[str, object]], hits: list[Hit]
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Remove model findings that repeat a secret the guardrails already reported.

    The prompt tells the model not to report secrets, but a prompt is a
    request, not a guarantee: a model that sees a ``[REDACTED:...]``
    placeholder may still flag it. Guardrail findings are the authoritative
    source for secrets, so a model finding about a secret in a file where the
    guardrails found one is a duplicate.

    Returns:
        (kept, dropped)
    """
    secret_files = {h.file for h in hits if h.is_secret}
    kept: list[dict[str, object]] = []
    dropped: list[dict[str, object]] = []
    for f in model_findings:
        text = f"{f.get('title', '')} {f.get('detail', '')}"
        if f.get("file") in secret_files and _SECRET_TOPIC.search(text):
            dropped.append(f)
        else:
            kept.append(f)
    return kept, dropped
