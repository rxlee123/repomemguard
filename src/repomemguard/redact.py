"""Secret and PII redaction that runs before anything reaches long-term memory.

Each finding is replaced with ``[REDACTED:<kind>#<fp>]``. ``fp`` is the first 8 hex
characters of the secret's SHA-256. Auditors can then tell that two memories held
the *same* leaked credential, and the secret itself is never stored.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

__all__ = ["Finding", "RedactionResult", "redact", "contains_secret", "luhn_ok"]


@dataclass(frozen=True)
class Finding:
    kind: str
    fingerprint: str

    def as_dict(self) -> dict:
        return {"kind": self.kind, "fingerprint": self.fingerprint}


@dataclass
class RedactionResult:
    text: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def redacted(self) -> bool:
        return bool(self.findings)


def _fp(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


def luhn_ok(digits: str) -> bool:
    nums = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(nums) <= 19:
        return False
    total = 0
    for i, n in enumerate(reversed(nums)):
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


# Order matters: specific vendor formats first, then generic patterns.
# Each entry: (kind, compiled regex, index of the group holding the secret or 0).
_PATTERNS: list[tuple[str, re.Pattern[str], int]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), 0),
    ("meko_api_key", re.compile(r"\bmko_tkn_[A-Za-z0-9_\-]{8,}"), 0),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}"), 0),
    ("openai_key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}"), 0),
    ("stripe_key", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"), 0),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})"), 0),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), 0),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"), 0),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), 0),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/\-]{16,}=*)"), 1),
    ("url_credentials", re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:([^\s@/]+)@"), 1),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)[A-Z0-9_]*"
            r"\s*[:=]\s*[\"']?([^\s\"'\[]{6,})"
        ),
        1,
    ),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), 0),
    ("credit_card", re.compile(r"\b(?:\d[ \-]?){12,18}\d\b"), 0),
]

_PLACEHOLDER = re.compile(r"\[REDACTED:[a-z_]+#[0-9a-f]{8}\]")


def redact(text: str, *, redact_emails: bool = True) -> RedactionResult:
    """Return the redacted text plus the findings (kind and fingerprint only)."""
    if not text:
        return RedactionResult(text or "", [])
    findings: list[Finding] = []
    out = text
    for kind, pattern, group in _PATTERNS:
        if kind == "email" and not redact_emails:
            continue

        def _sub(m: re.Match[str], kind: str = kind, group: int = group) -> str:
            secret = m.group(group)
            if _PLACEHOLDER.fullmatch(secret) or secret.startswith("[REDACTED"):
                return m.group(0)
            if kind == "credit_card" and not luhn_ok(secret):
                return m.group(0)
            fp = _fp(secret)
            findings.append(Finding(kind, fp))
            token = f"[REDACTED:{kind}#{fp}]"
            if group == 0:
                return token
            start, end = m.start(group) - m.start(0), m.end(group) - m.start(0)
            whole = m.group(0)
            return whole[:start] + token + whole[end:]

        out = pattern.sub(_sub, out)
    return RedactionResult(out, findings)


def contains_secret(text: str) -> bool:
    return redact(text).redacted
