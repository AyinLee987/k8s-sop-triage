"""Explicitly zoned timestamps shared by frontend collection and offline log replay."""

import re
from datetime import datetime

NS = 10**9
STAMP = r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)"
EPOCH = datetime(1970, 1, 1)


def timestamp_ns(value):
    """Parse an explicit offset without rounding application nanoseconds into a neighbouring second."""
    if not isinstance(value, str) or not (m := re.fullmatch(STAMP, value, re.ASCII)):
        return None
    try:
        when = datetime.fromisoformat(m[1]) - EPOCH
    except ValueError:
        return None
    seconds = when.days * 86400 + when.seconds
    if m[3] != "Z":
        hours, minutes = int(m[3][1:3]), int(m[3][4:6])
        if m[3] == "-00:00" or minutes >= 60 or hours * 60 + minutes > 14 * 60:
            return None
        seconds -= (hours * 3600 + minutes * 60) * (1 if m[3][0] == "+" else -1)
    return seconds * NS + int((m[2] or "").ljust(9, "0"))
