import pytest

from scripts import checkout_silence as s

LINE = '{"timestamp":"2026-11-25T11:06:00.215106729Z"}'


def test_bucket_and_strict_bounds():
    clocks = [s.ZERO + s.MS * k for k in (214, 215, 216, 421, 422, 423)]
    counts = s.group([*clocks, None, s.clock(LINE, "ship", False)])
    assert counts == {
        "before": 1,
        "at_left": 1,
        "inside": 3,
        "inside_left_bucket": 1,
        "at_right": 1,
        "after": 1,
        "unknown": 1,
    }


def test_multi_and_ms():
    assert s.clock("ship/server: " + LINE, "ship", True) == s.ZERO + 215106729
    assert s.clock('{"time":1795604760422}', "pay", False) == s.ZERO + s.RIGHT


@pytest.mark.parametrize(
    "line,multi",
    [
        ("GetCartAsync called", False),
        ("ship/other: " + LINE, True),
        ("other/server: " + LINE, True),
        (LINE, True),
        (LINE[:-1] + ',"time":1795604760215}', False),
        ('{"time":1795604760215,"time":1795604760216}', False),
        ('{"time":1795604760}', False),
        ('{"time":1795604760215.25}', False),
    ],
)
def test_cannot_place(line, multi):
    assert s.clock(line, "ship", multi) is None


def check(window, shown=0, visible=15):
    page = {"shown": shown, "multiple_containers": False, "total": 5}
    p = {"pod_name": "pod", "filter": None, "exclude_filter": None}
    row = s.entry(page, p, "", window, 28, 14, visible, "productcatalogservice")
    return dict(zip(s.HEAD, row, strict=True))


def test_zero_after_time():
    data = check((s.ZERO - 737 * s.NS, s.ZERO + 163 * s.NS, None))
    assert data["covers"] == 1
    assert data["total"] == 5
    assert data["shown"] == data["eligible"] == data["unknown"] == 0
    assert check((s.ZERO, s.ZERO + s.LEFT, None))["covers"] == 0


@pytest.mark.parametrize(
    "window,shown,visible",
    [
        ((s.ZERO, s.ZERO + s.NS, None), 1, 15),
        ((s.ZERO, s.ZERO + s.NS, None), 0, 14),
        ((s.ZERO, s.ZERO + s.NS, None), 0, 28),
        ((None, s.ZERO + s.NS, None), 0, 15),
        ((s.ZERO + 1, s.ZERO + s.NS, None), 0, 15),
    ],
)
def test_invalid(window, shown, visible):
    with pytest.raises(ValueError):
        check(window, shown, visible)
