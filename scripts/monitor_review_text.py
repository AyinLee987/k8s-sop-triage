"""Stable per-report anonymization shared by R228 and R229."""

import re

from scripts import harness_session as h

MASK = re.compile(
    r"https?://[A-Za-z0-9./_?:%&=\-]+|[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}|"
    r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b|"
    r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b|"
    r"\b[a-f0-9]{16,}\b|\b(?:sop-copy|sop-lab|lab-check)[a-z0-9._-]*|"
    r"\bF[TLV][0-9]{2}(?:-r[0-9])?\b|(?<=-)[a-z0-9]{8,11}-[a-z0-9]{5}\b",
    flags=re.IGNORECASE | re.ASCII,
)


def redact(text):
    aliases = {}

    def token(m):
        return aliases.setdefault(m[0], f"[ID{len(aliases) + 1}]")

    result = MASK.sub(token, text)
    h.safe(result)
    return (
        "\n".join(f"{i:03} {line}" for i, line in enumerate(result.splitlines(), 1))
        + "\n"
    )
