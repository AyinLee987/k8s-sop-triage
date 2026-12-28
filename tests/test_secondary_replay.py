"""Tests use artificial snippets only."""

import pytest

from scripts.secondary_audit import BINDINGS, project, rule, validate_labels
from scripts.secondary_review import make_order, valid_item


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("当前窗口贡献 0 次", True),
        ("贡献为0。", True),
        ("贡献为零", True),
        ("贡献为 0.2%", False),
        ("贡献为0．5秒", False),
        ("贡献约1%", False),
        ("有贡献，0次错误", False),
    ],
)
def test_literal_control(text, ok):
    assert rule(text) == ok


def test_item_quote_is_source_specific():
    original = {"report": "this happened yesterday", "ticket": "our issue is current"}
    item = {
        "ticket_quote": "our issue",
        "report_quote": "happened yesterday",
        "move": False,
        "reason": "observed",
        "missing": "impact",
    }
    assert valid_item(item, original)
    assert not valid_item({**item, "ticket_quote": "yesterday"}, original)
    assert not valid_item(
        {**item, "report_quote": "happened"},
        {"report": "changed", "ticket": original["ticket"]},
    )
    assert not valid_item({**item, "move": None}, original)


def test_randomization_excludes_no_secondary():
    papers = {
        ("FL01", "sol"): {"secondary": {}},
        ("FL02", "sol"): {"secondary": {"2": {}}},
    }
    order = make_order(papers)
    assert len(order) == 8
    assert all(row["case"] == "FL02" for row in order)
    assert [r["rep"] for r in order] == 4 * [1] + 4 * [2]


def test_same_target_different_mechanism_not_merged():
    ticket = {
        "secondary": {
            "2": {
                "object": "n/Pod/shippingservice-abc",
                "mechanism": "unknown",
                "cause": "text",
            },
            "3": {
                "object": "n/Deployment/paymentservice",
                "mechanism": "app",
                "cause": "payment declined",
            },
        }
    }
    grade = {
        "extras": [
            {"target": "shippingservice", "quote": "text"},
            {"target": "paymentservice", "quote": "payment declined"},
        ],
        "causes": [{"target": "paymentservice", "expected": "network", "ok": False}],
    }
    validate_labels(("FL10", "sol"), ticket, grade)
    ticket["secondary"]["3"]["mechanism"] = "network"
    with pytest.raises(ValueError):
        validate_labels(("FL10", "sol"), ticket, grade)


def test_projection_can_never_fix_wrong_primary_by_removing_extra():
    rows = [
        {"case": c, "author": a, "item": i, "move": extra, "arm": "test", "rep": 1}
        for (c, a, i), (_, _, extra) in BINDINGS.items()
    ]
    grades = {
        ("FL10", "sol"): {"success": False, "locations_and_mechanisms": False},
        ("FL05", "sol"): {"success": False, "locations_and_mechanisms": True},
        ("FL08", "astra"): {"success": True, "locations_and_mechanisms": True},
        ("FL01", "astra"): {"success": False, "locations_and_mechanisms": True},
    }
    projected = project(grades, rows, "test", 1)
    assert projected == {"passes": 2, "total": 4, "gained": ["FL05/sol"], "lost": []}
    for r in rows:
        if (r["case"], r["author"]) == ("FL08", "astra"):
            r["move"] = True
    assert project(grades, rows, "test", 1)["lost"] == ["FL08/astra"]
