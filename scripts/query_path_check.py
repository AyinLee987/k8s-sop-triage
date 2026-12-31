"""R419. Check query attribution by descending from each complete HTTP span."""

import math
import re
from collections import Counter, defaultdict
from numbers import Real

HTTP = re.compile(r"^(?:GET|POST|DELETE|PUT|OPTIONS|PATCH|HEAD) /")
US = 1_000_000


def _identifier(value):
    if isinstance(value, (str, bytes)):
        return bool(value.strip())
    return isinstance(value, Real) and math.isfinite(value)


def _covered(events):
    # Sweep all boundaries. An interval covered by several queries counts once.
    total = depth = previous = 0
    for point in sorted(events):
        if depth:
            total += point - previous
        depth += events[point]
        previous = point
    return total


def check(rows, leader, cut, computed):
    """Reconstruct the keyed ledger independently. No trace IDs in errors."""
    service, operation = leader
    # Count over the whole file, even rows outside the time or service filter.
    counts = Counter((r[0], r[1]) for r in rows)
    roots = []
    children = defaultdict(list)
    for trace, span, parent, src, op, start, duration in rows:
        if (
            src != service
            or not _identifier(trace)
            or not _identifier(span)
            or counts[trace, span] != 1
        ):
            continue
        if (
            start is None
            or duration is None
            or duration < 0
            or not (math.isfinite(start) and math.isfinite(duration))
        ):
            continue
        stop = start + duration
        if start < cut - 600 * US or stop >= cut + 60 * US or start < cut <= stop:
            continue
        name = op if isinstance(op, str) else ""
        if HTTP.match(name):
            # HTTP nodes never enter the child index. Descents therefore stop
            # at the next HTTP and its queries belong only to that inner root.
            roots.append((trace, span, start, stop))
        elif _identifier(parent):
            children[trace, parent].append((span, start, stop, name))
    del counts
    expected = {}
    for trace, root, left, right in roots:
        hits = 0
        boundaries = Counter()
        stack = [(root, left, right)]
        while stack:
            parent, begin, end = stack.pop()
            for span, start, stop, name in children.get((trace, parent), ()):
                if begin <= start <= stop <= end:
                    stack.append((span, start, stop))
                    if name.startswith("find "):
                        hits += int(name == operation)
                        boundaries[start] += 1
                        boundaries[stop] -= 1
        if hits:
            expected[trace, root] = [int(left >= cut), hits, _covered(boundaries)]
    if computed != expected:
        raise ValueError("R419 downward HTTP query attribution disagrees")
