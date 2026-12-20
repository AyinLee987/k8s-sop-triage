"""A complete retry list is independent of the tool's pre-time text count."""

import pytest

from scripts import log_filter_forms as tools
from scripts import log_retry_decisions as lab


def test_frozen_two_authors_per_case_and_one_guided_review():
    cases = lab.assignment()
    assert len(cases) == 8 and set(cases) == set(lab._OBSERVED)
    assigned = lab.review_assignment()
    assert len(assigned) == 4
    for condition in set(cases.values()):
        members = {i for i, value in cases.items() if value == condition}
        assert len(members) == 2 and len(members & assigned) == 1
    sent = [
        i
        for i in assigned
        if lab.review(lab.requests(i)[:2], guided=True) != lab.review(lab.requests(i)[:2], guided=False)
    ]
    assert sorted(sent) == [5653, 9126]


def test_cutoff_is_inclusive_and_rows_are_not_attempts():
    def record(t, id_, kind="retry"):
        return {"trace": lab._TARGET, "timestamp": lab._stamp(t), "event": kind, "attempt_id": id_}

    rows = [
        record(-151, "pre"),
        record(-150, "left"),
        record(-149, "left"),
        record(300, "right"),
        record(301, "late"),
        record(0, "ignore", "failed"),
        {**record(1, "wrong_trace"), "trace": "other"},
    ]
    assert lab.target(rows, "short") == ["left", "right"]
    assert lab.target(rows, "closed") == ["late", "left", "right"]


@pytest.mark.parametrize(
    "change",
    [
        {"limit": 30},
        {"filter": "other"},
        {"namespace": "other"},
        {"end_time": lab._stamp(2001)},
        {"start_time": lab._stamp(-2001)},
        {"end_time": lab._stamp(-151)},
        {"start_time": "-100"},
        {"start_time": None},
    ],
)
def test_only_the_two_frozen_snapshot_bounds_may_be_submitted(change):
    with pytest.raises(ValueError):
        lab.query(lab.requests(1240)[0] | change)


def test_snapshot_pair_only_moves_one_retry_and_preserves_other_rows(monkeypatch):
    monkeypatch.setattr(tools, "fixture", lambda *args, **kwargs: kwargs["container_lines"])
    for kind in lab._ORDERS:
        a, b = [lab.fixture(None, None, kind, inside).splitlines() for inside in (False, True)]
        assert len(a) == len(b) == 6
        assert [n for n, (x, y) in enumerate(zip(a, b, strict=True)) if x != y] == [4]
        assert a[4].replace(lab._stamp(lab._WINDOWS[kind] + 210), lab._stamp(210)) == b[4]


def test_same_body_and_a_matching_id_do_not_resolve_an_indistinguishable_pair(monkeypatch):
    row = {"timestamp": lab._stamp(-122), "event": "retry", "trace": lab._TARGET, "attempt_id": "b27"}
    monkeypatch.setattr(lab, "read", lambda page, *_: (page, [row]))
    view = lab._views(["same", "same"], lab.requests(1240)[0], 1, "short", ("b27",))
    assert view["all_target_ids"] and not view["different"]
    assert lab._views(["a", "b"], lab.requests(1240)[1], 2, "short", ("b27",))["different"]
