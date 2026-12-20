"""No downloaded code required. The in-memory double is trusted only inside each test."""

import json
from dataclasses import replace

import pytest
from test_product_route import SOURCE, write_source

from experiments.business import recommendation_intervals as ri
from experiments.business import recommendation_log

P = ri.Span("process", "trace", "outer", "above", ri.PARENT, 100, 500, 450)
C = ri.Span("process", "trace", "child", "outer", ri.CHILD, 110, 370)


def test_before_marker_collisions_and_indistinguishable_marginals(tmp_path, monkeypatch):
    monkeypatch.setattr(recommendation_log, "DIGEST", write_source(tmp_path, SOURCE))
    result = ri.run(tmp_path)
    assert result == ri.run(tmp_path / "src")
    assert result["distinct_ordinary"] == 5 and result["distinct_paired"] == 9
    assert len(result["cases"]) == 9
    assert result["same_marginals_added_client_us"] == [[200_000, 0], [0, 200_000]]
    assert all(x not in json.dumps(result) for x in ("DEMO", "product_ids", "trace", "local-secret"))
    normal = result["cases"][0]
    assert normal["handler_us"] > normal["marker_us"] > 0
    for offset, extra in ((1, 200_000), (5, 400_000)):
        cases = result["cases"][offset : offset + 4]
        assert {r["handler_us"] - normal["handler_us"] for r in cases} == {extra}
        assert [r["marker_us"] - normal["marker_us"] for r in cases] == [extra, extra, extra, 0]
        assert [r["added_us"] for r in cases] == [
            (extra, 0, 0),
            (0, extra, 0),
            (extra // 2, extra // 2, 0),
            (0, 0, extra),
        ]


def test_do_not_import_untrusted_module(tmp_path):
    write_source(tmp_path, SOURCE)
    with pytest.raises(ValueError, match="mismatch"):
        ri.run(tmp_path)


def test_matching_with_other_overlapping_calls_on_same_process():
    # Same trace, two concurrent handlers, same start and end, no use of ordering.
    other = replace(P, span="second")
    alt = replace(C, span="short", parent="second", end_us=111)
    remote = replace(C, trace="another")
    for rows in ((remote, C, alt), (alt, C, remote)):
        assert ri.split(P, rows) == ri.Intervals(10, 260, 80, 50)
        assert ri.split(other, rows) == ri.Intervals(10, 1, 339, 50)
    assert ri.split(P, (alt,)) is None
    assert ri.split(P, (remote, alt)) is None


@pytest.mark.parametrize(
    "rows",
    [
        (),
        (C, C),
        (C, replace(C, span="another")),
        (C, replace(C, parent="other")),
        (C, replace(C, span=P.span, parent="other")),
        (None,),
        [C],
        None,
    ],
)
def test_missing_duplicate_or_ambiguous_client(rows):
    assert ri.split(P, rows) is None


@pytest.mark.parametrize(
    "change",
    [
        {"start_us": True},
        {"end_us": 2**63},
        {"end_us": 450.0},
        {"start_us": -1},
        {"start_us": 111},
        {"marker_us": None},
        {"marker_us": 501},
        {"marker_us": 369},
        {"trace": ""},
        {"process": "elsewhere"},
        {"span": "outer "},
        {"parent": "child"},
        {"parent": "outer"},
        {"parent": []},
        {"method": ri.CHILD},
        {"success": False},
        {"success": 1},
    ],
)
def test_invalid_handler(change):
    assert ri.split(replace(P, **change), (C,)) is None


@pytest.mark.parametrize(
    "change",
    [
        {"method": "_OTHER"},
        {"method": ri.PARENT},
        {"marker_us": 111},
        {"start_us": 99},
        {"end_us": 451},
        {"end_us": 109},
        {"start_us": False},
        {"end_us": "370"},
        {"trace": "another"},
        {"parent": None},
        {"span": "outer"},
        {"span": ""},
        {"process": "somewhere"},
        {"success": False},
        {"success": 1},
    ],
)
def test_invalid_or_unrelated_client(change):
    assert ri.split(P, (replace(C, **change),)) is None


def test_genuinely_empty_intervals_are_not_missing_evidence():
    child = replace(C, start_us=100, end_us=100)
    assert ri.split(P, (child,)) == ri.Intervals(0, 0, 350, 50)
    assert ri.split(P, (replace(C, start_us=100, end_us=450),)) == ri.Intervals(0, 350, 0, 50)
