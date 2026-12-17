"""Minimize literal credential fields at the shared tool boundary.

These helpers retain setting names and reference types. They are not a general
secret scanner for arbitrary logs or application text.
"""

from __future__ import annotations

import re

HIDDEN = "[value hidden]"
_PRIVATE = re.compile(
    r"(?:^|[_.-])(?:password|passwd|passphrase|pwd|secret|token|api[_-]?key|private[_-]?key|access[_-]?key"
    r"|client[_-]?secret|rediscli_auth|redis_pass|requirepass|masterauth)(?:$|[_.-])",
    re.IGNORECASE | re.ASCII,
)
_AUTH_LINE = re.compile(
    r"""^\s*["']?(requirepass|masterauth|masteruser|aclfile|user)["']?(?=\s|$)""",
    re.IGNORECASE | re.ASCII,
)


def literal(name, value):
    """Only direct assignments go here. Do not turn a Secret reference into an override."""
    return HIDDEN if _PRIVATE.search(name) else value


def redis_line(line):
    """Hide all directive arguments including spaces, quoted values and ACLs."""
    if match := _AUTH_LINE.match(line):
        return f"{match[1].lower()} {HIDDEN}"
    return line


def redis_conf(text):
    # splitlines() also splits on vertical tabs and several Unicode characters.
    # These can occur inside arguments, where exposing a suffix would be unsafe.
    return "".join(redis_line(part) for part in re.split(r"(\r\n|[\r\n])", text))


def config_value(key, value):
    if _PRIVATE.search(key) or key.lower().endswith((".acl", ".pem", ".key")):
        return HIDDEN
    if key.lower().endswith(".conf"):
        # Mask before truncating or caching. Preserve non-authentication lines.
        return redis_conf(value)
    return value
