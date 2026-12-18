"""Give the offline and receipt-side readers the same candidate locations."""

import pytest
from test_endpoint_query import query, review
from test_endpoint_retry import GUARDED, PARTIAL, _review
from test_query_comparison import ITERATE

from triage import endpoint_query


@pytest.mark.parametrize(
    "expr,possible",
    [
        (PARTIAL, ["endpoints", "addresses", "nested_ports"]),
        (PARTIAL.replace(".endpoints[]", ".endpoints[]?"), ["addresses", "nested_ports"]),
        (PARTIAL.replace(".addresses[]", ".addresses[]?"), ["endpoints", "nested_ports"]),
        (
            PARTIAL.replace(".addresses[]", ".addresses[]?").replace(".endpoints[]", ".endpoints[]?"),
            ["nested_ports"],
        ),
        (GUARDED, ["nested_ports"]),
    ],
)
def test_static_review_cannot_promote_a_possible_iterator_to_a_known_failure(expr, possible):
    item = query(expr, err=ITERATE)
    (row,) = review(item)
    assert row["issue"] == "port_iteration" and row["possible_sources"] == possible
    (receipt,) = _review(item)["observations"]
    text = endpoint_query.explain(row)
    assert "端口应从所属切片读取" in text
    if len(possible) > 1:
        assert receipt["risk_only"] == "port_iteration"
        assert receipt["possible_sources"] == possible
        assert "无法唯一确定" in text
        assert ("地址列表" in text) == ("addresses" in possible)
        assert ("端点列表" in text) == ("endpoints" in possible)
    else:
        assert receipt["issue"] == "port_iteration"
        assert "只有端点内" in text


def test_legacy_field_hint_does_not_become_a_proof():
    text = endpoint_query.explain({"issue": "port_iteration"})
    assert "无法唯一确定" in text and "只有端点内" not in text
