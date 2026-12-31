"""Check a handoff's declared withdrawals without scoring or editing either list."""

_FIELDS = {"service", "mechanism", "action", "page"}
_MECHANISMS = ("app", "network", "cpu", "other", "unknown")


def _index(entries):
    if type(entries) is not list:
        raise ValueError("entries must be a list")
    index = {}
    for line, row in enumerate(entries, 1):
        if type(row) is not dict or row.keys() != _FIELDS:
            raise ValueError(f"invalid fields on line {line}")
        service = row["service"]
        if (
            type(service) is not str
            or not service
            or service != service.strip()
            or service in index
        ):
            raise ValueError(f"invalid or duplicate service on line {line}")
        if (
            row["action"] not in ("dispatch", "watch")
            or row["mechanism"] not in _MECHANISMS
            or (row["action"] == "dispatch" and row["mechanism"] == "unknown")
            or type(row["page"]) is not int
            or row["page"] < 0
        ):
            raise ValueError(f"invalid entry on line {line}")
        index[service] = (line, row)
    return index


def compare(before, after, retract):
    """Compare one-based original lines by exact service name.

    The caller checks membership in the incident's service and evidence catalogs.
    A move to watch takes precedence over a simultaneous mechanism change.
    """
    original, current = _index(before), _index(after)
    if (
        type(retract) is not list
        or any(type(n) is not int or not 1 <= n <= len(before) for n in retract)
        or len(set(retract)) != len(retract)
    ):
        raise ValueError("expected unique, in-range original line numbers")

    changes = []
    for service, (line, old) in original.items():
        if old["action"] != "dispatch":
            continue
        next_line, new = current.get(service, (None, None))
        if new is None:
            kind = "removed"
        elif new["action"] == "watch":
            kind = "demoted"
        elif old["mechanism"] != new["mechanism"]:
            kind = "replaced"
        else:
            continue
        changes.append(
            {"line": line, "service": service, "kind": kind, "next_line": next_line}
        )

    expected = {change["line"] for change in changes}
    declared = set(retract)
    return {
        "expected": sorted(expected),
        "missing": sorted(expected - declared),
        "spurious": sorted(declared - expected),
        "changes": changes,
    }
