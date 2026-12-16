"""Only aggregate evidence from an existing observation is retained."""

import json
from copy import deepcopy

import pytest
from test_route_mix import mix

from triage import repair_routes, route_snapshot


def _entry(stats, routes):
    recorder = repair_routes.Recorder("synthetic", "batch")
    bundle = recorder.bundle()
    recorder.add("initial", stats, routes)
    assert bundle["version"] == 1 and list(bundle["polls"]) == ["initial"]
    return json.loads(json.dumps(bundle["polls"]["initial"]))


def _read(entry, stats, **changes):
    binding = {"scenario": "synthetic", "mode": "batch", "key": "initial", "stats": stats}
    return repair_routes.table(entry, **(binding | changes))


@pytest.mark.parametrize("change", [{"scenario": "second"}, {"mode": "per_action"}, {"key": "r1.t1.first"}])
def test_receipt_binds_run_and_poll_position(change):
    stats, routes = mix(2, 96, slow_home=2)
    entry = _entry(stats, routes)
    assert _read(entry, stats) == routes
    with pytest.raises(ValueError):
        _read(entry, stats, **change)


def test_identical_http_totals_do_not_allow_crossed_tables_or_omitted_snapshots():
    a, first = mix(2, 96, slow_home=2)
    b, second = mix(2, 96, slow_cart=2)
    assert a == b and first != second
    assert route_snapshot.validate(a, second)
    entry = _entry(a, first)
    for changed in (
        entry | {"snapshot": second},
        entry | {"snapshot": None},
        entry | {"logs": "private"},
        entry | {"sha256": "0" * 64},
        {},
        None,
    ):
        with pytest.raises(ValueError):
            _read(changed, a)
    with pytest.raises(ValueError):
        _read(entry, a | {"since": "2026-01-01T00:00:15Z"})
    unavailable = _entry(a, None)
    assert _read(unavailable, a) is None
    with pytest.raises(ValueError):
        _read(unavailable | {"snapshot": first}, a)


def test_even_a_new_digest_cannot_validate_inconsistent_counts():
    stats, routes = mix(2, 96, slow_home=2)
    invalid = deepcopy(routes)
    invalid["routes"]["GET /"]["ge180"] = 0
    with pytest.raises(ValueError):
        _read(_entry(stats, invalid), stats)


def test_reusing_a_key_does_not_overwrite_the_original():
    recorder = repair_routes.Recorder("synthetic", "batch")
    a, first = mix(2, 96, slow_home=2)
    recorder.add("initial", a, first)
    saved = deepcopy(recorder.bundle())
    with pytest.raises(ValueError):
        recorder.add("initial", a, None)
    assert saved == recorder.bundle()
