"""Infer positive restart counters from one row for two regular containers."""

import re

Verdict = tuple[bool | None, bool | None, tuple[str, ...] | None]
_UNKNOWN: Verdict = (None, None, None)
_NONE: Verdict = (False, False, ())
_SOME: Verdict = (True, None, None)
_WIDTH = {"first": 2, "native": 1, "named": 3, "unnamed": 2}
_LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
_COUNT = re.compile(r"[0-9]+")


def judge(mode: str, row: list[str]) -> Verdict:
    """Return any restart, server restart, and sorted owners, where identifiable."""
    if (
        type(mode) is not str
        or type(row) is not list
        or len(row) != _WIDTH.get(mode)
        or any(type(cell) is not str for cell in row)
    ):
        return _UNKNOWN

    counters = row[-1].split(",")
    if len(counters) != (1 if mode in ("first", "native") else 2) or not all(
        _COUNT.fullmatch(value) for value in counters
    ):
        return _UNKNOWN
    positive = [bool(value.strip("0")) for value in counters]
    if mode == "native":
        return _SOME if positive[0] else _NONE
    if mode == "first":
        # The first declared name need not own the first reported counter.
        return _SOME if _LABEL.fullmatch(row[0]) and positive[0] else _UNKNOWN

    declared = row[0].split(",")
    if (
        len(declared) != 2
        or len(set(declared)) != 2
        or "server" not in declared
        or not all(_LABEL.fullmatch(name) for name in declared)
    ):
        return _UNKNOWN
    if mode == "unnamed":
        if all(positive):
            return True, True, tuple(sorted(declared))
        return _SOME if any(positive) else _NONE

    status = row[1].split(",")
    if len(status) != 2 or set(status) != set(declared):
        return _UNKNOWN
    owners = tuple(
        sorted(name for name, yes in zip(status, positive, strict=True) if yes)
    )
    return bool(owners), "server" in owners, owners
