"""Bind each application send/receive event to its Kubernetes log prefix."""

import calendar
import json
import re
from datetime import datetime
from itertools import pairwise
from urllib.parse import unquote

NS = 10**9
ROLES = ("client", "server")


def stamp(value):
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z", value)
    if not m:
        raise ValueError("need UTC timestamp")
    base = calendar.timegm(datetime.strptime(m[1], "%Y-%m-%dT%H:%M:%S").timetuple())
    return base * NS + int((m[2] or "").ljust(9, "0"))


def wire_time(trace):
    # Do not store or print request headers or any other CLI debug fields.
    matched = set(
        re.findall(r"[?&]sinceTime=(\d{4}-\d\d-\d\dT[\d:.]+Z)", unquote(trace))
    )
    if len(matched) != 1:
        raise ValueError("could not verify transmitted bound")
    return stamp(matched.pop())


def source(i):
    return "client" if i % 4 in (0, 3) else "server"


def parse(text, role, *, complete):
    if role not in ROLES:
        raise ValueError("role")
    result = {}
    end = False
    for line in text.splitlines():
        if end:
            raise ValueError("extra output")
        tag, body = line.split(" ", 1)
        prefix = stamp(tag)
        if body == "done":
            end = True
            continue
        fields = json.loads(body)
        if (
            not isinstance(fields, list)
            or len(fields) != 4
            or any(type(x) is not int for x in fields)
        ):
            raise ValueError("invalid marker")
        i, kind, wall, mono = fields
        key = (i - 1) * 4 + kind
        if not (
            1 <= i <= 300
            and 0 <= kind < 4
            and source(key) == role
            and key not in result
            and wall > 0
            and mono >= 0
        ):
            raise ValueError("event identity")
        result[key] = (wall, mono, prefix, tag)
    if complete and (
        not end or list(result) != [i for i in range(1200) if source(i) == role]
    ):
        raise ValueError("incomplete event sequence")
    return result


def assemble(full, pull):
    merged = {}
    for role in ROLES:
        merged.update(parse(full[role], role, complete=True))
    ordered = [merged[i] for i in range(1200)]
    origin = (min(min(w, t) for w, _, t, _ in ordered) // NS - 1) * NS
    mono = {"client": ordered[0][1], "server": ordered[1][1]}
    data = {
        "rows": [
            [w - origin, m - mono[source(i)], t - origin]
            for i, (w, m, t, _) in enumerate(ordered)
        ],
        "queries": [],
    }
    boundaries = [396]
    for i, (before, after) in enumerate(pairwise(ordered)):
        if after[2] < before[2]:
            boundaries.append(i)
            break
    for at in boundaries:
        got = []
        effective = []
        for role in ROLES:
            text, bound = pull(role, merged[at][-1])
            effective.append(bound - origin)
            rows = parse(text, role, complete=False)
            if any(merged[key] != value for key, value in rows.items()):
                raise ValueError("changed event")
            got.extend(rows)
        data["queries"].append(
            {"at": at, "got": sorted(got), "effective_ns": effective}
        )
    return data
