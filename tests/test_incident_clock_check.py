"""Exercise inclusion bounds, ambiguity and read completeness."""

import pytest

from scripts import incident_clock_check as clock


@pytest.mark.parametrize(
    "t,step,expected",
    [
        (10, 1, (True, True, True)),
        (19, 1, (True, True, True)),
        (20, 1, (False, False, False)),
        (9, 1, (False, False, False)),
        (9, 2, (False, False, True)),
        (19, 2, (True, False, True)),
        (9, 12, (False, False, True)),
    ],
)
def test_bounds(t, step, expected):
    assert clock.band(10, 20, t, step) == expected


def test_overlap_and_ambiguity():
    get = ("GET", "/")
    main = get, ((10, 20), (11, 25))
    alt = ("POST", "/"), ((20, 24), (22, 27))
    assert list(clock.intervals([main, alt], "/", 0)) == [((10, 20), 0), ((11, 25), 1)]
    with pytest.raises(ValueError):
        list(clock.intervals([main, main], "/", 0))


def test_missing_first_page():
    name = "frontend-instance server"
    source = {"logs": {name: "2026-01-02T10:00:00Z {}\n2026-01-02T10:00:01Z {}"}}
    with pytest.raises(ValueError):
        list(clock.records(source, "frontend", [{"streams": {name: [[2, 2]]}}]))


def event(k, end):
    return (
        10 + end,
        {
            "message": "request complete" if end else "request started",
            "http.req.id": k,
            "http.req.method": "GET",
            "http.req.path": "/",
            "timestamp": f"2026-01-02T10:00:0{end}Z",
        },
    )


def test_pair_by_id():
    assert len(list(clock.requests([event(1, 0), event(1, 1)]))) == 1
    for events in (
        [event(1, 0), event(2, 1)],
        [event(2, 0)],
        [event(1, 0)] * 2,
        [event(1, 0), event(1, 1)] * 2,
    ):
        with pytest.raises(ValueError):
            list(clock.requests(events))
