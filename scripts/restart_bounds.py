"""What two visible projections of the same pair of regular containers establish."""

import re

from scripts.restart_owner_trial import PODS, cells

_LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")


def _number(text):
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError("invalid restart counter")
    return int(text)


def _row(tables, pod, mode):
    text = tables.get(mode)
    if not isinstance(text, str) or not (row := cells(mode, text)[pod]):
        raise ValueError("missing or invalid visible row")
    return row


def reference(batch, pod, start, choice) -> str:
    """Report server then peer, using only counts and name bindings on the selected screens."""
    if (
        not isinstance(batch, dict)
        or not isinstance(tables := batch.get("tables"), dict)
        or pod not in PODS
        or start not in ("first", "named")
        or choice not in ("native", "unnamed", "named", "skip")
    ):
        raise ValueError("invalid restart view")

    declared = counts = ()
    server_slots = (0, 1)
    total = None
    for mode in (start, choice):
        if mode == "skip":
            continue
        row = _row(tables, pod, mode)
        if mode == "native":
            total = _number(row[0])
            continue

        names = tuple(row[0].split(","))
        values = tuple(_number(value) for value in row[-1].split(","))
        size = 1 if mode == "first" else 2
        if (
            len(names) != size
            or len(set(names)) != size
            or any(not _LABEL.fullmatch(name) for name in names)
            or (size == 2 and "server" not in names)
            or len(values) != size
        ):
            raise ValueError("invalid container projection")
        # Declaration and status are two independent arrays. Across screens
        # each array must agree with its own previously displayed prefix.
        if names[: len(declared)] != declared or values[: len(counts)] != counts:
            raise ValueError("contradictory screens")
        declared, counts = names, values
        if mode == "named":
            status = row[1].split(",")
            if len(status) != 2 or set(status) != set(names):
                raise ValueError("incomplete status names")
            server_slots = (status.index("server"),)

    if len(counts) == 2:
        if total is not None and sum(counts) != total:
            raise ValueError("inconsistent total")
        seconds = (counts[1],)
    elif total is not None:
        if total < counts[0]:
            raise ValueError("total below visible counter")
        seconds = (total - counts[0],)
    else:
        # Every unobserved nonnegative integer is either zero or positive.
        # Each class has one representative, without assuming an upper bound.
        seconds = (0, 1)

    possible = set()
    for second in seconds:
        values = (counts[0], second)
        for slot in server_slots:
            possible.add((values[slot] > 0, values[1 - slot] > 0))
    return "".join(
        "Y" if all(column) else "N" if not any(column) else "?"
        for column in zip(*possible, strict=True)
    )
