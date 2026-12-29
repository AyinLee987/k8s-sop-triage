from xml.etree import ElementTree as et

import pytest
from test_crossed_rpc_replay import case

from scripts import crossed_rpc_plot as p


def test_chart_contains_ten_target_boxes_and_four_segments_per_case():
    rows = [case(i) for i in range(1, 11)]
    root = et.fromstring(p.render(rows))
    n = sum(x.get("stroke-width") == "2" for x in root.findall(".//{*}rect"))
    assert n == 10
    assert len([x for x in root.findall(".//{*}rect") if x.get("height") == "9"]) == 80
    assert p.parts(rows[1], p.rpc.scene(2)["target"]) == [1.0, 181.0, 1.0, 1.0]
    assert p.parts(rows[2], p.rpc.scene(3)["target"]) == [1.0, 0.0, 1.0, 158.0]
    assert p.cells("BY") == ("BY", "BX", "AY", "AX")


def test_chart_rejects_missing_clocks_and_invalid_coverage():
    rows = [case(i) for i in range(1, 11)]
    rows[1]["health"]["X"]["Readiness"] = [0, 0, 0]
    with pytest.raises(ValueError):
        p.render(rows)


def test_unmatched_joint_must_be_explicit_and_complete():
    rows = [case(i) for i in range(1, 11)]
    for v in rows[8]["rows"]:
        if v[0][1] == "X":
            for j in (4, 5, 6):
                v[j] += 220 * p.rpc.MS
    assert p.render(rows).count("超出匹配范围，单列") == 1
    rows[8]["queue"]["drops"] = 1
    with pytest.raises(ValueError):
        p.render(rows)
    rows[1] = case(2)
    for v in rows[2]["rows"]:
        v[8] = v[13] = None
    with pytest.raises(ValueError):
        p.render(rows)
