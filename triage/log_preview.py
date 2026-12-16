"""Selectable first page of a local log observation. The caller keeps the original for exact lookups."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from statistics import median

ALARM = re.compile(r"\b(error|exception|fail(?:ed|ure)?|warn(?:ing)?|panic|fatal|critical)\b", re.IGNORECASE)
VARIABLE = re.compile(r"\b[\da-f:.-]{6,}\b|\d+|[\w-]{24,}", re.IGNORECASE)
POLICIES = ("tail", "ends", "diverse", "guarded")
FOOTER = re.compile(r"(?m)^={80}\r?\nLOG QUERY METADATA\r?\n={80}\r?\n")
HTTP_ERRORS = frozenset(map(str, range(500, 600)))
TRUNCATION_PREFIX = "[... PREVIOUS LOGS ABOVE THIS LINE HAVE BEEN TRUNCATED]"


def clipped(body):
    """A leading pinned truncation warning occupies space but is never a log row."""
    return isinstance(body, str) and body.lstrip().startswith(TRUNCATION_PREFIX)


def log_signals(body):
    """Apply only to log lines, excluding the echoed filters in the Holmes footer."""
    return [
        name
        for name, pattern in (
            ("collector_busy", r"collector busy"),
            ("payment_refusal", r"cannot process visa_electron|unacceptedcreditcard"),
            ("connection_refused", r"connection refused"),
            ("deadline", r"deadline exceeded|i/o timeout"),
            ("empty_cart", r"EmptyCartAsync called"),
            ("checkout_paid", r"payment went through"),
        )
        if re.search(pattern, body, re.IGNORECASE)
    ]


def split_output(text):
    """Only split the pinned footer shape, preserving every byte and any previous matching log content."""
    marks = list(FOOTER.finditer(text))
    if len(marks) != 1 or not text.rstrip("\r\n").endswith("=" * 80):
        return text, ""
    end = marks[0].start()
    footer = text[end:]
    if "Total logs found before filtering:" not in footer or "Display: Showing" not in footer:
        return text, ""
    while end and text[end - 1] in "\r\n":
        end -= 1
    return text[:end], text[end:]


def failed_pairs(lines):
    """Only pairs visible within this one response."""
    failures, errors = set(), set()
    for line in lines:
        item = parse(line)
        req = item.get("http.req.id")
        if not isinstance(req, str) or not req:
            continue
        if item.get("message") == "request error":
            errors.add(req)
        if item.get("message") == "request complete" and str(item.get("http.resp.status")) in HTTP_ERRORS:
            failures.add(req)
    return failures & errors


def parse(line):
    try:
        item = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return item if isinstance(item, dict) else {}


def latency(item):
    value = item.get("http.resp.took_ms")
    if type(value) in (float, int) and 0 <= value <= 10**9 and math.isfinite(value):
        return value
    return -1


def observations(lines):
    """Exact line counts within this returned page. Not a request rate or full-window SLO."""
    counters = Counter()
    checkout = []
    for line in lines:
        counters.update(log_signals(line))
        item = parse(line)
        if item.get("message") != "request complete":
            continue
        counters["completed_lines"] += 1
        status = str(item.get("http.resp.status"))
        if status in HTTP_ERRORS:
            counters["5xx_lines"] += 1
        elapsed = latency(item)
        if elapsed < 0:
            counters["invalid_latency"] += 1
            continue
        if elapsed >= 180:
            counters["slow_180ms_lines"] += 1
        if item.get("http.req.path") == "/cart/checkout":
            checkout.append(elapsed)
    if checkout:
        counters.update(checkout_timed_lines=len(checkout), checkout_p50_ms=median(checkout))
    return dict(counters)


def _profile(line):
    item = parse(line)
    text = str(item.get("message", line))
    level = str(item.get("level") or item.get("severity", ""))
    status = item.get("http.resp.status")
    failed = type(status) is int and status >= 400
    important = bool(failed or item.get("error") or ALARM.search(level + " " + text))
    family = (level, str(status), VARIABLE.sub("#", text[:160]))
    return important, family, latency(item)


def _order(lines, policy):
    n = len(lines)
    if policy == "tail":
        yield from reversed(range(n))
        return
    if policy == "ends":
        for i in range((n + 1) // 2):
            yield from (i, n - 1 - i)
        return
    # No report, question id, benchmark labels or reviewer expressions here.
    yield 0
    yield n - 1
    profiles = list(map(_profile, lines))
    slow = max(range(n), key=lambda i: profiles[i][2])
    if profiles[slow][2] >= 0:
        yield slow
    groups = {}
    for i, (important, family, _) in enumerate(profiles):
        groups.setdefault((important, family), []).append(i)
    ordered = sorted(groups, key=lambda key: (not key[0], len(groups[key])))
    # First cover uncommon message formats. For deeper pages prefer time boundaries.
    for key in ordered:
        yield groups[key][0]
    for key in ordered:
        yield groups[key][-1]
    yield from reversed(range(n))


@dataclass(frozen=True)
class Page:
    fingerprint: bytes
    indexes: tuple[int, ...]
    count: int
    include_counts: bool = False

    def extract(self, original, first=None, last=None):
        """Default to the preview. Exact expansion is bounded, local and one-based, with inclusive endpoints."""
        if hashlib.sha256(original.encode()).digest() != self.fingerprint:
            raise ValueError("observation changed")
        lines = original.splitlines(keepends=True)
        if first is not None or last is not None:
            if type(first) is not int or type(last) is not int or not 1 <= first <= last <= self.count:
                raise ValueError("invalid line range")
            return "".join(lines[first - 1 : last])
        if len(self.indexes) == self.count:
            return original
        header = f"[sample of {self.count} lines; omitted lines available by number]\n"
        if self.include_counts:
            counts = observations(lines)
            if counts:
                header += (
                    "[counts in returned data only, before sampling; absent counters are zero or unavailable] "
                )
                header += json.dumps(counts, sort_keys=True, separators=(",", ":")) + "\n"
        return header + "".join(f"{i + 1} {lines[i]}" for i in self.indexes)


def select(original, limit, policy="diverse"):
    if type(limit) is not int or limit < 1 or policy not in POLICIES:
        raise ValueError("invalid page request")
    lines = original.splitlines(keepends=True)
    size = len(lines)
    digest = hashlib.sha256(original.encode()).digest()
    full = Page(digest, tuple(range(size)), size)
    if size <= limit:
        return full
    indexes = set()
    for i in _order(lines, policy):
        indexes.add(i)
        if len(indexes) == limit:
            break
    page = Page(digest, tuple(sorted(indexes)), size, policy == "guarded")
    if policy == "guarded":
        shown = [lines[i] for i in page.indexes]
        if log_signals(original) != log_signals("".join(shown)) or failed_pairs(lines) != failed_pairs(shown):
            return full
    # Numbering tiny lines can cost more than returning the entire answer.
    return page if len(page.extract(original).encode()) < len(original.encode()) else full
