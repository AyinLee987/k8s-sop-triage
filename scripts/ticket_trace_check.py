"""R405. Independently rebuild completed RPC groups in file order, with no groupby."""

import math

from scripts import ticket_transfer as tt

US = 1_000_000


def _part(bucket):
    values, known, errors = bucket
    if not values:
        return None
    values.sort()

    def quantile(q):
        pos = (len(values) - 1) * q
        lo = int(pos)
        frac = pos - lo
        a, b = values[lo], values[math.ceil(pos)]
        # Match the two interpolation branches used by Series.quantile.
        change = b - a
        value = a + change * frac if frac < 0.5 else b - change * (1 - frac)
        return round(float(value), 2)

    return [len(values), quantile(0.5), quantile(0.9), known, errors]


def _change(a, b):
    if a is None or b is None:
        return 0.0
    ratio = b[2] / max(0.001, a[2])
    if a[3] and b[3]:
        ratio += 10 * (b[4] / b[3] - a[4] / a[3])
    return round(ratio, 2)


def _valid_time(t):
    try:
        return math.isfinite(t) and t >= 0
    except (TypeError, ValueError, OverflowError):
        return False


def check(frame, cut, record):
    """Raise ValueError on a count, value, operation alias or ordering mismatch."""
    if not isinstance(record, dict) or not set(tt.COLUMNS) <= set(frame.columns):
        raise ValueError("invalid trace input")
    aliases = {}
    groups = {}
    counts = [0, 0]
    origin = int(cut) * US
    columns = (frame[c] for c in tt.COLUMNS)
    for service, op, start, duration, status in zip(*columns, strict=True):
        if not (
            isinstance(service, str)
            and service.strip()
            and isinstance(op, str)
            and op.strip()
            and _valid_time(start)
            and _valid_time(duration)
        ):
            continue
        end = start + duration
        if not origin - 600 * US <= end < origin + 60 * US:
            continue
        if op not in aliases:
            aliases[op] = tt.safe_name(op, len(aliases))
        key = service, op
        if key not in groups:
            groups[key] = ([[], 0, 0], [[], 0, 0])
        side = int(end >= origin)
        counts[side] += 1
        bucket = groups[key][side]
        bucket[0].append(float(duration) / 1000)
        try:
            code = float(status)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isnan(code):
            bucket[1] += 1
            bucket[2] += int(code != 0 and not 200 <= code <= 399)
    if record.get("spans") != counts:
        raise ValueError("completed span counts differ")
    rows = []
    for (service, op), (before, after) in groups.items():
        a, b = _part(before), _part(after)
        rows.append([service, aliases[op], a, b, _change(a, b)])
    rows.sort(key=lambda row: -row[-1])
    if record.get("trace") != rows[:20]:
        raise ValueError("completed trace ranking differs")
