"""Independent, synthetic single-Pod worlds. Keep poll and case keys off the policy path."""

from dataclasses import dataclass
from datetime import timedelta
from random import Random
from uuid import UUID

from scripts.log_window_repro import BASE

_ORDER = ("POST", "/cart/checkout")
_BROWSE = (("GET", "/"), ("GET", "/cart"), ("POST", "/cart"))


@dataclass(frozen=True)
class _Scene:
    # Swapping the first two designated durations keeps both checkout
    # median conventions and the entire global duration multiset invariant.
    orders: tuple[int, ...]
    other: tuple[int, ...]
    limit: int
    delay: int
    tail: int = 0
    failed: bool = False
    burst: bool = False
    container_ms: int = 0
    app_ms: int = 0
    replay: bool = False


_SCENES = (
    _Scene((180, 10, 200, 215, 240), (179, 10, 18, 23, 66, 89, 111), 16, 10),
    _Scene(
        (290, 55, 75, 80, 215),
        (130, 10, 13, 23, 28, 44, 55, 82, 110, 126, 136, 140),
        4,
        45,
        tail=14,
    ),
    _Scene(
        (180, 30, 205, 210, 230, 440),
        (45, 14, 33, 50, 57, 81, 112, 160),
        3,
        20,
        failed=True,
    ),
    _Scene(
        (203, 21, 38, 48, 320),
        (114, 26, 53, 66, 100, 112, 141, 154, 160, 179, 179),
        3,
        10,
        burst=True,
    ),
    _Scene(
        (185, 20, 212, 303, 420),
        (170, 11, 23, 35, 46, 67, 73, 89, 91),
        5,
        15,
        container_ms=3500,
    ),
    _Scene(
        (207, 62, 89),
        (179, 10, 14, 23, 36, 65, 99, 101, 111, 125, 142, 167),
        5,
        30,
        app_ms=11000,
    ),
    _Scene(
        (215, 85, 220, 265, 378),
        (37, 22, 38, 49, 60, 77, 80, 93),
        6,
        20,
        replay=True,
    ),
    _Scene(
        (183, 21, 90, 116, 280),
        (179, 15, 72, 91, 143, 166, 167),
        4,
        25,
        tail=6,
        container_ms=-6000,
        failed=True,
    ),
    _Scene(
        (390, 18, 25, 30, 50, 210, 260),
        (165, *range(14, 110, 4)),
        6,
        210,
        tail=10,
    ),
    _Scene((235, 26, 30, 60, 171, 260, 265), (178, 42, 74, 93, 145, 179), 5, 0),
)


def _alias(rng):
    return str(UUID(int=rng.getrandbits(128), version=4))


def _render(scene, swap, layout, rng):
    # Host times determine availability. The stream uses CRI times and the
    # completion has its own application stamp. All offsets are milliseconds.
    seconds = 180
    end = seconds * 1000
    poll, stream = [], []

    def emit(t, route, ms, status=200, *, sampled=False):
        stamp = BASE + timedelta(milliseconds=t + scene.app_ms)
        row = {
            "timestamp": stamp.isoformat(timespec="milliseconds").replace(
                "+00:00", "Z"
            ),
            "message": "request complete",
            "http.req.id": _alias(rng),
            "session": _alias(rng),
            "http.req.method": route[0],
            "http.req.path": route[1],
            "http.resp.status": status,
            "http.resp.took_ms": ms,
        }
        stream.append((t + scene.container_ms, row))
        if sampled:
            poll.append(row.copy())

    # Retained history preceding the monitor's --since-time.
    emit(-18000, _ORDER, 210)
    emit(-12345, _BROWSE[1], 270)
    orders, other = list(scene.orders), list(scene.other)
    if swap:
        orders[0], other[0] = other[0], orders[0]
    events = [
        (_ORDER, ms, 500 if scene.failed and i == 0 else 200)
        for i, ms in enumerate(orders)
    ]
    events.extend(
        (_BROWSE[i % len(_BROWSE)], ms, 200) for i, ms in enumerate(other, len(other))
    )
    count = len(events)
    last = end - (10000 if scene.replay else 100)
    for i, index in enumerate(layout):
        if scene.burst:
            t = 110050 + i * 42
        elif scene.delay == 0:
            t = i * end // (count - 1)
        else:
            t = 7000 + i * (last - 7000) // (count - 1)
        emit(t, *events[index], sampled=True)

    if scene.replay:
        # The last successful poll has already cut. Only the later tool
        # stream has a repeated completion and a contradictory same-ID row.
        original = next(row for row in poll if row["http.req.path"] == _ORDER[1])
        changed = next(row for row in poll if row["http.req.path"] != _ORDER[1])
        stream.append((end - 6000, original.copy()))
        stream.append((end - 3000, {**changed, "http.resp.took_ms": 310}))

    tail_start = max(500, (scene.delay - seconds) * 1000)
    for i in range(scene.tail):
        route = _ORDER if i % 3 == 1 else _BROWSE[i % len(_BROWSE)]
        emit(end + tail_start + i * 1050, route, (180, 215, 39, 71)[i % 4])
    return {
        "poll": poll,
        "stream": stream,
        "seconds": seconds,
        "delay": scene.delay,
        "limit": scene.limit,
    }


def fixtures():
    """Fresh paired fixtures. No scenario metadata, IDs or membership hints in labels."""
    rng = Random(230174)
    worlds = []
    for scene in _SCENES:
        layout = list(range(len(scene.orders) + len(scene.other)))
        rng.shuffle(layout)
        if scene.container_ms > 0 or scene.app_ms > 0:
            # Put the contested route at the last poll boundary.
            pos = layout.index(len(scene.orders))
            layout[pos], layout[-1] = layout[-1], layout[pos]
        if scene.burst:
            # Both swapped rows can be buried in one second of arrivals.
            for i, index in enumerate((0, len(scene.orders))):
                pos = layout.index(index)
                layout[pos], layout[i] = layout[i], layout[pos]
        for swap in (False, True):
            worlds.append(_render(scene, swap, layout, rng))
    rng.shuffle(worlds)
    return {f"W{i:02d}": world for i, world in enumerate(worlds, 1)}
