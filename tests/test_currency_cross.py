import copy
from collections import Counter

import pytest

from experiments.business import currency_cross as s


@pytest.fixture(scope="module")
def measurements():
    return s.evaluate(s.load())


def test_roster_and_calibration(measurements):
    assert len(measurements) == 66
    assert len({r["id"] for r in measurements}) == 66
    counts = Counter((r["method"], r["mode"]) for r in measurements)
    assert set(counts.values()) == {3}
    assert len(counts) == 22
    assert not any(r["defects"] for r in measurements)


@pytest.mark.parametrize(
    ("view", "shape", "unique"),
    [
        ("none", 0, 0),
        ("target", 6, 6),
        ("intensity", 9, 9),
        ("grid", 33, 9),
        ("outer", 33, 12),
    ],
)
def test_observed_limits(measurements, view, shape, unique):
    for method in s.METHODS:
        m = s.metrics([r for r in measurements if r["method"] == method], view)
        assert m["retained"] == m["valid"] == 33
        assert m["unique"] == unique
        assert m["correct_shape"] == shape
        assert m["gray"] == m["empty"] == m["wrong"] == m["wrong_shape"] == 0


@pytest.mark.parametrize("cause", list(s.SHAPE))
def test_signatures_survive_lossless_views(cause):
    values = {
        edge: {
            k: (320 if cause == "both" and edge == "AX" else 160) if v else 2
            for k, v in s.expected(cause, edge).items()
        }
        for edge in s.EDGES
    }
    previous = set(s.SHAPE)
    for view in ["none", "target", "grid", "outer"]:
        answer = s.decide(values, view)
        assert cause in answer["candidates"]
        assert set(answer["candidates"]) <= previous
        previous = set(answer["candidates"])
    assert answer["shape"] == s.SHAPE[cause]


def test_similar_histories_have_different_wait_sources(measurements):
    for item in measurements:
        if item["mode"] in ("early", "x_up", "x_down"):
            assert item["choices"]["outer"]["candidates"] == [
                "early",
                "late",
                "x_down",
                "x_up",
            ]
        if item["mode"] in ("a_up", "a_down"):
            assert item["choices"]["outer"]["candidates"] == [
                "a_down",
                "a_up",
                "client_wait",
            ]


def test_visibility_and_unread_values(measurements):
    row = copy.deepcopy(measurements[0]["values"])
    assert set(s.visible(row, "target")) == {"AX"}
    assert set(s.visible(row, "grid")["BX"]) == {"elapsed", "business"}
    before = s.decide(row, "target")
    row["AX"]["outer"] = object()
    del row["BX"]
    assert s.decide(row, "target") == before
    assert s.decide({}, "none")["candidates"] == sorted(s.SHAPE)


@pytest.mark.parametrize(
    ("elapsed", "result"), [(40, False), (40.01, None), (99.99, None), (100, True)]
)
def test_gray_values(elapsed, result):
    assert s.bucket(elapsed) is result


def test_do_not_force_choices_on_unusable_evidence():
    row = {"AX": {"elapsed": 1, "business": None}}
    decision = s.decide(row, "target")
    assert decision["gray"] and not decision["single"] and not decision["shape"]
    assert not s.compatible({"AX": {"elapsed": 1, "business": 100}})[0]
    for invalid in (float("nan"), float("inf"), -1, True):
        with pytest.raises(ValueError):
            s.bucket(invalid)


def test_double_hold_is_audited_separately():
    row = next(x for x in s.load()["rows"] if x["mode"] == "both")
    row["measurements"]["AX"]["down"] = []
    assert "AX_down_missing" in s.defects(row)
    assert s.decide(s.readings(row), "grid")["shape"] == "cross"


def test_missing_or_rebound_row_is_never_scored():
    raw = s.load()
    raw["rows"][-1]["measurements"]["AY"]["id"] = "wrong"
    with pytest.raises(ValueError):
        s.evaluate(raw)
    raw["rows"].pop()
    with pytest.raises(ValueError):
        s.evaluate(raw)


def test_failed_calibration_stops_replay():
    raw = s.load()
    bad = next(r for r in raw["rows"] if r["phase"] == "calibration")
    bad["measurements"]["AY"]["client"][1] += 100
    with pytest.raises(ValueError):
        s.evaluate(raw)


def test_defects_are_counted_without_replacement(measurements):
    bad = {**measurements[0], "defects": ["skew"]}
    stats = s.metrics([bad, *measurements[1:]], "grid")
    assert stats["valid"] == 65 and stats["excluded"] == 1


def test_save_once(tmp_path):
    dest = tmp_path / "measurements.jsonl"
    s.save(s.load(), dest)
    assert s.load(dest) == s.load()
    with pytest.raises(FileExistsError):
        s.save(s.load(), dest)


def test_failed_worker_keeps_raw_rows_but_never_scores_partial_data(tmp_path):
    raw = s.load()
    raw["failure"] = raw["rows"][2]["id"]
    raw["rows"] = raw["rows"][:2]
    dest = tmp_path / "partial.jsonl"
    s.save(raw, dest)
    assert s.load(dest) == raw
    with pytest.raises(ValueError, match=raw["failure"]):
        s.evaluate(s.load(dest))
