"""Keep plain text reasons separate from the original structured answer."""

import pytest

from scripts import nic_reason_review as m


def test_unique_reference():
    assert m.span("网络仍可能", "仍可能", "possible", m.STANCE) == ["possible", 2, 3]
    with pytest.raises(ValueError):
        m.span("网络网络", "网络", "possible", m.STANCE)
    with pytest.raises(ValueError):
        m.span("网络", "网络", "absent", m.STANCE)


def test_agreement_and_conflict():
    a = {"delay": ["exclude", 1, 5], "zero": ["exclude_delay", 1, 4]}
    b = {"delay": ["possible", 1, 5], "zero": ["absent"]}
    assert m.consensus([a, None], "delay") == "missing"
    assert m.consensus([a, b], "delay") == "disagree"
    assert m.consensus([a, a], "zero") == "exclude_delay"


def test_option_is_not_prose():
    marks = {
        "001": {"marks": {"network": "possible"}},
        "002": {"marks": {"network": "excluded"}},
    }
    rows = {
        k: {
            "marks": {
                "delay": ["exclude" if x == "001" else "insufficient"],
                "zero": ["absent"],
            }
        }
        for k, (x, _) in m.design(marks).items()
    }
    v = m.reconcile(marks, rows)
    assert v["001"]["text_only_exclusion"] and v["002"]["insufficient_only"]
    assert all(r["zero"] == "absent" for r in v.values())
