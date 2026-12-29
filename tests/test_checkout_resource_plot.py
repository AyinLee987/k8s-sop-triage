"""Every action cell should follow the recorded order, not the plan or the target."""

from xml.etree import ElementTree

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414
from test_checkout_resource_outcomes import examples as examples  # noqa: PLC0414
from test_checkout_resource_replay import observations as observations  # noqa: PLC0414
from test_checkout_resource_votes import trial as trial  # noqa: PLC0414

from scripts import checkout_resource_plot as chart


def line(svg, name):
    return [v.text for v in svg.find(f"{{*}}g[@id='{name}']").findall("{*}text")]


def test_swapped_names_disjoint_metrics(trial, observations):
    body = chart.render(trial, observations)
    svg = ElementTree.fromstring(body)
    assert "4 次结算延迟中有 4 次" in body
    assert line(svg, "window-2") == [
        "02",
        "A 路结算",
        "新增",
        "B 订单",
        "A 结算",
        "B 订单",
        "A 结算",
    ]
    assert line(svg, "window-1")[2:] == ["未查"] * 4
    assert line(svg, "totals-selected")[1:] == ["4/8", "8/8"] * 2
    assert line(svg, "totals-plan")[1:] == ["0/8"] * 4
    assert len(svg.findall(".//{*}path")) == 24


def test_joint_not_summed_as_single():
    assert (
        chart.name({"kind": "order", "requested": ["ordersA", "M"]})
        == "A 订单 → B 结算"
    )
    assert chart.name({"kind": "joint", "requested": ["A", "ordersA"]}) == "联合查询"


def test_unsealed_data_refused(trial, observations):
    trial["votes"]["prefix"] = "different"
    with pytest.raises(ValueError):
        chart.render(trial, observations)
