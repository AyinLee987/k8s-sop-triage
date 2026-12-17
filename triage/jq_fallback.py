"""Narrow, review-only compatibility checks for a fallback inside a jq object value.

The expression is never executed. Recognizing a field does not establish that
the rest of the program parses, that the path exists or that a fallback is intended.
"""

from __future__ import annotations

import json
import re

# The mask uses one quote per complete JSON string. A quote cannot be
# emitted by unquoted input. Track offsets to avoid touching other bytes.
_WORD = r"[A-Za-z_][A-Za-z0-9_]*"
_FIELD = re.compile(
    rf'\s*(?:{_WORD}|")\s*:\s*'
    rf'(?P<value>\.{_WORD}(?:\.{_WORD}|\["\])*\s*//\s*")\s*',
    re.ASCII,
)
_OPEN = {"(": ")", "[": "]", "{": "}"}
_DIAGNOSTIC = (
    "jq expression failed. jq: error: syntax error, unexpected //, expecting '}' "
    "(Unix shell quoting issues?) at <top-level>, line 1:"
)


def _fields(text):
    """List only comma-delimited fields directly inside a balanced object."""
    chars, offsets, stack, matches = [], [], [], []
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        ch = text[i]
        offsets.append(i)
        if ch == '"':
            # Interpolation and non-JSON escapes require a jq parser.
            token, end = decoder.raw_decode(text, i)
            token.encode("utf8")
            i = end
        elif ch == "#" or (ch.isspace() and ch not in " \r\n\t"):
            return None
        else:
            i += 1
        if ch in _OPEN:
            if len(stack) >= 64:
                return None
            stack.append((_OPEN[ch], len(chars) + 1))
        elif ch in ")]},":
            if not stack or stack[-1][0] != "}":
                if ch != "," and (not stack or stack.pop()[0] != ch):
                    return None
            else:
                if ch not in "},":
                    return None
                _, start = stack.pop()
                field = "".join(chars[start:])
                if match := _FIELD.fullmatch(field):
                    left, right = match.span("value")
                    matches.append((offsets[start + left], offsets[start + right]))
                if ch == ",":
                    stack.append(("}", len(chars) + 1))
        chars.append(ch)
    if not stack and len(matches) == 1 and "".join(chars).count("//") == 1:
        return matches[0]
    return None


def grouped(expression):
    """Return a private comparison string with one extra pair of parentheses, never a dispatch."""
    if not isinstance(expression, str) or not 0 < len(expression) <= 8192:
        return None
    try:
        if len(expression.encode("utf8")) > 8192 or "\x00" in expression:
            return None
        span = _fields(expression)
    except (ValueError, RecursionError, OverflowError):
        return None
    if span:
        start, end = span
        return expression[:start] + "(" + expression[start:end] + ")" + expression[end:]
    return None


def confirmed(expression, stderr):
    """Only accept the observed single-error form with the complete expression echoed."""
    if not isinstance(stderr, str) or not grouped(expression) or "\n" in expression or "\r" in expression:
        return False
    text = stderr.replace("\r\n", "\n")
    lines = text.removesuffix("\n").split("\n")
    return (
        len(lines) == 3
        and lines[0] == _DIAGNOSTIC
        and lines[1].strip(" \t") == expression.strip(" \t")
        and lines[2] == "jq: 1 compile error"
    )
