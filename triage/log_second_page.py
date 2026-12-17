"""Plan a single follow-up against the same privately retained log body."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from triage import log_preview

MAX_BYTES = 2 * 1024 * 1024
MAX_LINES = 50_000
STRATEGIES = ("expand", "alarm", "previous", "diverse")
_INVALID = "invalid retained log page"


def _digest(body):
    if type(body) is not str or len(body) > MAX_BYTES:
        raise ValueError(_INVALID)
    try:
        encoded = body.encode("utf8")
    except UnicodeEncodeError:
        raise ValueError(_INVALID) from None
    if len(encoded) > MAX_BYTES:
        raise ValueError(_INVALID)
    return sha256(encoded).digest()


@dataclass(frozen=True, slots=True, repr=False)
class Page:
    """Private zero-based row positions. No text or digest belongs in a report."""

    first: tuple[int, ...]
    indexes: tuple[int, ...]
    bytes: int
    _digest: bytes

    def extract(self, body: str) -> str:
        """Verify the entire source, including the original line endings, before extraction."""
        if _digest(body) != self._digest:
            raise ValueError(_INVALID)
        lines = body.splitlines()
        return "\n".join(lines[i] for i in self.indexes)


def _priority(lines, start, strategy):
    if strategy == "diverse":
        yield from log_preview._order(lines[:start], "diverse")
        return
    stop = start if strategy == "previous" else len(lines)
    for i in reversed(range(stop)):
        if strategy != "alarm" or log_preview.ALARM.search(lines[i]):
            yield i


def plan(body: str, n: int, strategy: str, *, byte_cap: int | None = None) -> Page:
    """First show the last n rows, then at most 2n whole rows within the follow-up budget.

    The first oversized candidate ends selection. Count one LF between rows,
    with no line labels, footer or trailing newline. An empty page costs zero.
    """
    if (
        type(n) is not int
        or n < 1
        or type(strategy) is not str
        or strategy not in STRATEGIES
        or (byte_cap is not None and (type(byte_cap) is not int or byte_cap < 0))
    ):
        raise ValueError(_INVALID)
    digest = _digest(body)
    lines = body.splitlines()
    if (
        not n < len(lines) <= MAX_LINES
        or any(not line.strip() for line in lines)
        or log_preview.clipped(body)
        or log_preview.FOOTER.search(body)
    ):
        raise ValueError(_INVALID)

    start = len(lines) - n
    chosen = set()
    size = 0
    for i in _priority(lines, start, strategy):
        if i in chosen:
            continue
        cost = len(lines[i].encode("utf8")) + int(bool(chosen))
        if byte_cap is not None and size + cost > byte_cap:
            break
        chosen.add(i)
        size += cost
        if len(chosen) == 2 * n:
            break
    return Page(tuple(range(start, len(lines))), tuple(sorted(chosen)), size, digest)
