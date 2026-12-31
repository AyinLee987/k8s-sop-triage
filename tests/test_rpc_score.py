"""Synthetic R337 choices and dispatch transitions."""

import json
from copy import deepcopy

import pytest

from scripts import rpc_score as r


def choice(name, dispatch="hold"):
    return {"service": name, "dispatch": dispatch, "other": True}


@pytest.fixture
def data():
    labels = {
        "q3": {"service": "cart", "fault": "return"},
        "q2": {"service": "mail", "fault": "call"},
        "q1": {"service": "cart", "fault": "return"},
        "q4": {"service": "cart", "fault": "call"},
    }
    rows = {}
    for key, label in labels.items():
        right = label["service"]
        rows[key] = {
            "T": choice("web"),
            "M": choice(right),
            "TP": choice("web", "send"),
            "TL": choice(right),
            "MP": choice(right, "send"),
            "ML": choice(right),
        }
    return rows, labels


def test_independent_comparisons_and_coverage(data):
    rows, labels = data
    saved = deepcopy(rows)
    result = r.score(rows, labels, {"q3", "q1"})
    assert rows == saved and result == json.loads(json.dumps(result))
    full, covered = result["all"], result["covered"]
    assert full["n"] == 4 and covered["n"] == 2
    assert full["arms"]["TP"]["wrong_send"] == full["arms"]["TP"]["send"] == 4
    assert full["arms"]["TL"]["hits"] == full["arms"]["TL"]["hold"] == 4
    for pair, net in {
        "M_T": 4,
        "TP_T": 0,
        "TL_T": 4,
        "MP_M": 0,
        "ML_M": 0,
        "TL_TP": 4,
        "ML_MP": 0,
    }.items():
        assert full["pairs"][pair]["net"] == net
    main = full["pairs"]["TL_TP"]
    assert main["gain_cases"] == main["removed_wrong_send_cases"] == sorted(rows)
    assert main["gain_services"] == ["cart", "mail"]
    assert main["base_wrong"] == 4 and main["remaining_wrong"] == 0
    assert full["gate"]["T"]["passed"]
    assert not full["gate"]["M"]["passed"]
    assert covered["pairs"]["TL_TP"]["gain"] == 2
    assert not covered["gate"]["T"]["diverse"]
    assert not covered["gate"]["T"]["passed"]
    assert full["groups"] == [
        {"service": "cart", "fault": "call", "n": 1, "T": 1, "M": 0},
        {"service": "cart", "fault": "return", "n": 2, "T": 2, "M": 0},
        {"service": "mail", "fault": "call", "n": 1, "T": 1, "M": 0},
    ]


def test_hold_to_wrong_send_is_a_new_risk_even_without_a_loss(data):
    rows, labels = data
    rows["q3"].update(TP=choice("wrong"), TL=choice("other", "send"))
    rows["q4"].update(TP=choice("wrong", "send"), TL=choice("other"))
    full = r.score(rows, labels, set())["all"]
    pair = full["pairs"]["TL_TP"]
    assert pair["net"] == 2 and pair["loss"] == 0
    assert pair["unchanged_cases"] == pair["still_wrong_cases"] == ["q3", "q4"]
    assert pair["new_wrong_send_cases"] == ["q3"]
    assert pair["removed_wrong_send_cases"] == ["q1", "q2", "q4"]
    assert pair["remaining_wrong"] == 2
    assert not full["gate"]["T"]["passed"]


def test_net_gain_gate_is_not_a_zero_loss_requirement(data):
    rows, labels = data
    rows["q3"].update(TP=choice("cart", "send"), TL=choice("other"))
    full = r.score(rows, labels, set(rows))["all"]
    pair = full["pairs"]["TL_TP"]
    assert pair["net"] == 2 and pair["loss_cases"] == ["q3"]
    assert pair["new_wrong_send"] == 0 and pair["still_wrong"] == 0
    assert full["groups"][1]["T"] == 0
    assert full["gate"]["T"]["passed"]


def test_unpaired_is_not_a_correction_or_a_removed_misdispatch(data):
    rows, labels = data
    rows["q3"]["TL"] = None
    rows["q4"]["TP"] = None
    rows["q2"].update(M=None, ML=None, MP=None)
    result = r.score(rows, labels, {"q1", "q2"})
    full = result["all"]
    pair = full["pairs"]["TL_TP"]
    assert pair["unpaired_cases"] == ["q3", "q4"]
    assert pair["gain_cases"] == pair["removed_wrong_send_cases"] == ["q1", "q2"]
    assert pair["base_wrong"] == 3 and pair["net"] == 2
    assert full["arms"]["TL"]["missing_cases"] == ["q3"]
    assert full["pairs"]["M_T"]["unpaired_cases"] == ["q2"]
    assert not full["gate"]["T"]["passed"]
    assert result["covered"]["gate"]["T"]["passed"]
    for item in full["pairs"].values():
        assert sum(item[v] for v in ("gain", "loss", "unchanged", "unpaired")) == 4


def test_no_log_coverage_is_not_success(data):
    covered = r.score(*data, set())["covered"]
    assert covered["groups"] == [] and covered["n"] == 0
    assert not any(gate["passed"] for gate in covered["gate"].values())


def test_validate_scope_and_initial_binding(data):
    rows, labels = data
    with pytest.raises(ValueError):
        r.score(rows, labels, {"outside"})
    with pytest.raises(ValueError):
        r.score(rows, {}, set())
    rows["q1"]["T"] = None
    with pytest.raises(ValueError):
        r.score(rows, labels, set())
