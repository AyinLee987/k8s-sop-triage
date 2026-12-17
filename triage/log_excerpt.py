"""One private, cited follow-up assembled from previously retained log pages."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from triage import log_investigation, log_preview, log_second_page

MODES = ("single", "round_robin", "novel")
_INVALID = "invalid retained log excerpt"


def _require(ok):
    if not ok:
        raise ValueError(_INVALID)


def _sources(bodies):
    _require(type(bodies) in (tuple, list))
    return tuple(log_second_page._digest(body) for body in bodies)


def _cite(p, i, text):
    return f"[p{p + 1} l{i + 1}] {text}"


@dataclass(frozen=True, slots=True, repr=False)
class Excerpt:
    """Positions are zero-based. Only locally extracted text carries one-based references."""

    indexes: tuple[tuple[int, int], ...]
    bytes: int
    skipped: int
    _sources: tuple[bytes, ...]
    _content: bytes

    def extract(self, bodies) -> str:
        """Bind even unselected sources and the entire original page order."""
        _require(_sources(bodies) == self._sources)
        rows = []
        previous = None
        for pair in self.indexes:
            _require(type(pair) is tuple and len(pair) == 2 and all(type(x) is int for x in pair))
            p, i = pair
            _require(0 <= p < len(bodies) and (previous is None or previous < pair))
            if previous is None or previous[0] != p:
                lines = bodies[p].splitlines()
            _require(0 <= i < len(lines))
            rows.append(_cite(p, i, lines[i]))
            previous = pair
        text = "\n".join(rows)
        encoded = text.encode("utf8")
        _require(len(encoded) == self.bytes and sha256(encoded).digest() == self._content)
        return text


def _order(candidate, body, lines, n, cap):
    """Recover diverse priority without extending the candidate's byte-limited page."""
    page = candidate.page
    eligible = page.indexes
    stop = len(lines) - n
    _require(
        page.first == tuple(range(stop, len(lines)))
        and type(eligible) is tuple
        and len(eligible) <= 2 * n
        and all(type(i) is int and 0 <= i < stop for i in eligible)
        and eligible == tuple(sorted(set(eligible)))
        and type(page.bytes) is int
        and page.bytes == len(page.extract(body).encode("utf8")) <= cap
    )
    remaining = set(eligible)
    if not remaining:
        return
    for i in log_preview._order(lines[:stop], "diverse"):
        if i in remaining:
            remaining.remove(i)
            yield i
            if not remaining:
                return
    _require(not remaining)


def select(bodies, n, *, byte_cap, mode) -> Excerpt:
    """Spend at most 2*n whole lines and byte_cap UTF-8 bytes, including citations and LF.

    A skipped row exceeded the remaining bytes. It does not consume a
    novelty slot. Its family may still have a shorter representative.
    """
    _require(type(mode) is str and mode in MODES and type(bodies) in (list, tuple))
    bodies = tuple(bodies)
    candidates = log_investigation.candidates(bodies, n, byte_cap=byte_cap)
    lines = [body.splitlines() for body in bodies]
    _require([item.index for item in candidates] == [p for p, page in enumerate(lines) if len(page) > n])
    if mode == "single":
        candidates = log_investigation.preferred(candidates)[:1]

    novel = mode == "novel"
    seen = log_investigation._profiles(line for page in lines for line in page[-n:]) if novel else set()
    ranked = []
    for item in candidates:
        p = item.index
        _require(type(p) is int)
        for priority, i in enumerate(_order(item, bodies[p], lines[p], n, byte_cap)):
            shape = log_preview._profile(lines[p][i])[:2] if novel else None
            # Equal priorities visit each source in order before the next round.
            ranked.append((novel and not shape[0], priority, p, i, shape))

    chosen = {}
    size = skipped = 0
    for _, _, p, i, shape in sorted(ranked):
        if novel and shape in seen:
            continue
        row = _cite(p, i, lines[p][i])
        cost = len(row.encode("utf8")) + int(bool(chosen))
        if size + cost > byte_cap:
            skipped += 1
            continue
        chosen[p, i] = row
        size += cost
        if novel:
            seen.add(shape)
        if len(chosen) == 2 * n:
            break
    indexes = tuple(sorted(chosen))
    content = "\n".join(chosen[key] for key in indexes).encode("utf8")
    return Excerpt(indexes, size, skipped, _sources(bodies), sha256(content).digest())
