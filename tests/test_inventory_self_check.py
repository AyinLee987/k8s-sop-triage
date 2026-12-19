"""The three sealed author submissions are always rendered independently of runtime input."""

import pytest

from scripts import inventory_self_check as trial


def test_distinguish_default_from_raw_without_altering_the_submission(monkeypatch):
    calls = trial._calls()
    for who, items in calls.items():
        assert [i["arguments"]["namespace"] for i in items] == ["shop-east", "shop-west"]
        assert all(("// 0" in i["arguments"]["jq_expr"]) == (who != "D4") for i in items)
    monkeypatch.setitem(trial._LABELS, "A9", trial._LABELS["R5"])
    with pytest.raises(ValueError):
        trial._calls()


@pytest.mark.parametrize("labels", trial._LABELS.values())
def test_a_null_second_slot_is_a_row_and_cannot_be_replaced_with_the_first(labels):
    values = [
        ("checkout", 4, 3, "store/checkout:v5", "audit", "store/audit:7"),
        ("ledger", 2, 2, "store/ledger:v4", None, None),
        ("web", 3, 3, "store/web:v6", "audit", "store/audit:6"),
    ]
    rows = [dict(zip(labels, row, strict=True)) for row in values]
    data = {
        "scope": {
            "namespace": "shop-east",
            "resource": "deployments",
            "label_selector": None,
            "field_selector": None,
        },
        "results": rows,
        "total_items_processed": 3,
        "matches_found": 3,
    }
    trial._check(labels, "shop-east", data)
    with pytest.raises(ValueError):
        trial._check(labels, "shop-west", data)
    rows[1][labels[-1]] = rows[1][labels[3]]
    with pytest.raises(ValueError):
        trial._check(labels, "shop-east", data)
