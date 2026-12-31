"""R351. Attribute probe events to their own Pod and retain no raw identifiers."""

import json
import re
from datetime import datetime

from scripts import relay_input as inp

PROBE = re.compile(r"\b(readiness|liveness|startup) probe failed\b", re.IGNORECASE)
POD = re.compile(r"(?:[Pp]od/)?([a-z0-9-]+)-[a-z0-9]{8,11}-[a-z0-9]{5}")
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
TRUNCATED = re.compile(r"truncat|clipped|omitted|截断|省略", re.IGNORECASE)


def _age(value, clock, since):
    if not isinstance(value, str) or not STAMP.fullmatch(value):
        return "unknown"
    try:
        stamp = datetime.fromisoformat(value).timestamp()
    except ValueError:
        return "unknown"
    if since is not None and stamp < since:
        return "older"
    return "before" if stamp < clock else "after"


def _service(obj, kind=None):
    if isinstance(obj, dict):
        kind, obj = obj.get("kind"), obj.get("name")
    if kind not in (None, "Pod", "pod") or not isinstance(obj, str):
        return None
    match = POD.fullmatch(obj)
    return match[1] if match and match[1] in inp.NAMES else None


def _object(row):
    keys = [k for k in ("obj", "object", "involvedObject") if row.get(k)]
    name = _service(row[keys[0]], row.get("kind")) if len(keys) == 1 else None
    msg = row.get("msg", row.get("message", ""))
    # In these fixed projections, last, time and t are aliases of lastTimestamp.
    last = next(
        (row[k] for k in ("lastTimestamp", "last", "time", "t") if k in row), None
    )
    return name, msg, last


def _table(header, row):
    # The table uses fixed-width columns. NAME is the Event, never its target.
    columns = list(re.finditer(r"\S+", header))
    cells = {}
    for i, token in enumerate(columns):
        end = columns[i + 1].start() if i + 1 < len(columns) else None
        cells[token[0].upper()] = row[token.start() : end].strip()
    obj = cells.get("OBJ", cells.get("OBJECT"))
    last = cells.get("LAST", cells.get("TIME"))
    return (
        _service(obj, cells.get("KIND")),
        cells.get("MSG", cells.get("MESSAGE", "")),
        last,
    )


def _line(row):
    # The formatted jq output places Pod/name before the event reason and message.
    prefix = PROBE.split(row, maxsplit=1)[0]
    pods = re.findall(r"(?:^|\s)(Pod/[a-z0-9-]+)(?=\s|$)", prefix)
    service = _service(pods[0]) if len(pods) == 1 else None
    first = row.split(maxsplit=1)
    return service, row, first[0] if first else None


def _records(text, key):
    """Walk the actual rows array in place, including the two nested jq arrays."""
    decoder = json.JSONDecoder()
    start = re.search(r'"' + key + r'"\s*:\s*\[', text)
    inp.require(start)
    depth, i = 1, start.end()
    while depth:
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
        elif text[i] not in " \t\r\n,":
            obj, end = decoder.raw_decode(text, i)
            yield obj, i, end
            i = end
            continue
        i += 1


def _anchors(row, service, kind):
    # Require a complete Pod token, excluding a similarly named Event with a dot suffix.
    pod = re.escape(service) + r"-(?:\[ID\d+\]|[a-z0-9]{8,11}-[a-z0-9]{5})"
    names = list(re.finditer(r"(?<![a-zA-Z0-9_.-])" + pod + r'(?=["\s]|$)', row))
    phrases = [m for m in PROBE.finditer(row) if m[1].lower() == kind]
    if not names or not phrases:
        return None
    # If the name or message is repeated, require the complete evidence span.
    return min(m.start() for m in names + phrases), max(
        m.end() for m in names + phrases
    )


def _visibility(text, start, end, service, kind):
    row = text[start:end]
    anchors = _anchors(row, service, kind)
    if not anchors:
        return "masked"
    parts = inp.shorten(text)
    if len(parts) == 1:
        return "whole"
    for a, b in ((0, len(parts[0])), (len(text) - len(parts[1]), len(text))):
        if a <= start and end <= b:
            return "whole"
        if a <= start + anchors[0] and start + anchors[1] <= b:
            return "key"
    return "trimmed"


def events(
    raw_text: str, clean_text: str, book: dict, clock: int, since=None, *, query=None
) -> dict:
    """Count returned records, never the Event's occurrence count or a joined fragment."""
    inp.require(
        type(clock) is int and (since is None or type(since) is int and since <= clock)
    )
    inp.require(inp.clean(raw_text, book.copy()) == clean_text)
    obj = json.loads(raw_text)
    tabular = "rows" in obj
    key = "rows" if tabular else "results"
    records = list(_records(raw_text, key))
    fallback = bool(query and re.search(r"\.lastTimestamp\s*//", query))
    declared = obj.get("count" if tabular else "matches_found", len(obj[key]))
    clipped = bool(
        declared > len(obj[key])
        or obj.get("truncated")
        or TRUNCATED.search(str(obj.get("notes", "")))
    )
    try:
        json.loads(clean_text)
    except json.JSONDecodeError:
        # A suppressed sensitive line may have removed a JSON delimiter. Only
        # trust intact records whose exact line-aligned boundaries can be rebuilt.
        cleaned = None
    else:
        cleaned = list(_records(clean_text, key))
        inp.require(len(cleaned) == len(records))
    hits = []
    unknown = 0
    for idx, (record, a, b) in enumerate(records):
        if isinstance(record, dict):
            service, msg, last = _object(record)
        elif tabular:
            service, msg, last = _table(obj["header"], record)
        else:
            service, msg, last = _line(record)
        match = PROBE.search(msg) if isinstance(msg, str) else None
        if not match:
            continue
        if not service:
            unknown += 1
            continue
        kind = match[1].lower()
        if cleaned is not None:
            _, start, end = cleaned[idx]
            visible = _visibility(clean_text, start, end, service, kind)
        else:
            visible = "masked"
            sample = inp.clean(raw_text[a:b], book.copy())
            if clean_text.count(sample) == 1:
                start = clean_text.index(sample)
                visible = _visibility(
                    clean_text, start, start + len(sample), service, kind
                )
        hits.append(
            {
                "service": service,
                "kind": kind,
                "age": "unknown" if fallback else _age(last, clock, since),
                "visible": visible,
            }
        )
    return {"clipped": clipped, "rows": len(records), "unknown": unknown, "hits": hits}
