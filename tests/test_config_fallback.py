"""Synthetic shared-name excerpts and fixed-column records."""

import json
from copy import deepcopy

import pytest

from scripts.config_fallback import evaluate


def sample():
    data = {
        "rs": [
            [
                [1, 2, 3],
                "api",
                8,
                {"copies": 0, "basis": "spec", "limit": 200, "rev": 1},
            ],
            [
                [2, 4, 5],
                "api",
                9,
                {"copies": 1, "basis": "spec", "limit": 100, "rev": 2},
            ],
        ],
        "readings": [[[3, 8, 9], "api", 9, 2, 10, 300]],
    }
    record = {
        "cut": 8,
        "pages": [{"issued": i} for i in (1, 2, 4)],
        "rs": [[1, 6, 1, 6, 6, 1, 6], [None, None, 2, 7, 7, 2, 7]],
        "readings": [[0, 7, 0, 7, 7, 0, 7]],
    }
    return data, record


def test_scope_is_per_report_and_request_and_inputs_are_unchanged():
    inputs, records = {}, {}
    for k in ("x", "y"):
        inputs[k], records[k] = sample()
    selection = {"x": [2], "y": [1, 4]}
    before = deepcopy((inputs, records, selection))
    result = evaluate(inputs, records, selection)
    assert before == (inputs, records, selection)
    assert json.loads(json.dumps(result)) == result
    assert result["early"] == result["full"]
    full = result["full"]
    assert full["D"] == 2 and full["F"] == 1
    assert full["F_items"] == [["y", "api"]]
    assert full["lost_items"] == [["x", "api"]]
    assert full["mismatch"] == full["gained"] == 0


def test_later_page_repairs_loss_without_changing_metrics():
    doc, record = sample()
    doc["rs"].append([[5, 9, 10], *doc["rs"][1][1:]])
    record["pages"].append({"issued": 5})
    record["rs"].append(record["rs"][1])
    record["readings"][0][1] = None
    out = evaluate({"case": doc}, {"case": record}, {"case": [2]})
    assert out["early"]["lost"] == 1
    assert out["full"]["lost"] == 0 and out["full"]["F"] == 1


def test_f_gain_and_conflict_are_never_net_credited_together():
    doc, record = sample()
    record["rs"][1][1] = 7
    record["rs"][1][3] = None
    out = evaluate({"z": doc}, {"z": record}, {"z": [2]})
    assert out["full"]["gained_items"] == [["z", "api"]]
    doc["readings"][0][2] = 8
    out = evaluate({"z": doc}, {"z": record}, {"z": [2]})
    assert out["early"]["mismatch_items"] == [["z", "api"]]
    assert out["early"]["F"] == out["early"]["gained"] == 0


def test_page_without_eligible_rows_remains_a_valid_choice():
    out = evaluate(
        {"x": {"rs": [], "readings": []}},
        {"x": {"cut": 8, "pages": [{"issued": 1}], "rs": [], "readings": []}},
        {"x": [1]},
    )
    assert out["early"]["F"] == out["full"]["D"] == 0


@pytest.mark.parametrize(
    "bad", [{}, {"x": [3]}, {"x": [42]}, {"x": [2, 2]}, {"x": [True]}]
)
def test_invalid_requests_fail_closed(bad):
    doc, record = sample()
    with pytest.raises(ValueError):
        evaluate({"x": doc}, {"x": record}, bad)
