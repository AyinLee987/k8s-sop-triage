import pytest
from test_crossed_rpc_replay import case

from scripts import crossed_rpc_results as d
from scripts import crossed_rpc_views as v


def action(i, g):
    kind = v.rpc.scene(i)["kind"]
    choice = d.PRIORITY[kind]
    reads = {
        "位置": choice,
        "受影响侧": d.SIDE[kind],
        "能确认具体网络故障端": False,
        "可确认的首要具体成因": "未定",
        "可识别额外业务等待": False,
    }
    output = {
        "首查": choice,
        "受影响侧": d.SIDE[kind],
        "网络判断": "未定",
        "主机制已证实": False,
        "首要成因假设": "未定",
        "次因位置": "无",
    }
    return {
        "index": i,
        "view": g,
        "usage": [[123, 2, 13] for _ in range(3)],
        "read1": dict(reads),
        "read2": dict(reads),
        "act": output,
    }


def score(row):
    return d.evaluate(
        row, {"currency": {"covered": True}, "catalog": {"covered": False}}
    )


def setup_data():
    items = [case(i) for i in d.s.TASKS]
    return items, {
        "seed": 63,
        "results": [action(i, g) for i in d.s.TASKS for g in v.VIEWS],
    }


def test_columns_are_independent():
    row = action(3, "A")
    assert score(row)["reviewed_hit"]
    row["read1"]["位置"] = "未定"
    assert score(row)["hit"] and score(row)["disagree"]
    assert not score(row)["unsupported_hit"]
    row["read2"]["位置"] = "未定"
    assert score(row)["unsupported_hit"] and not score(row)["reviewed_hit"]
    row["act"]["主机制已证实"] = True
    row["act"]["网络判断"] = row["act"]["首要成因假设"] = "调用端网络"
    assert score(row)["overclaim"] and not score(row)["net_decidable"]
    for k in ("read1", "read2"):
        row[k]["能确认具体网络故障端"] = True
        row[k]["可确认的首要具体成因"] = "调用端网络"
    assert score(row)["net_supported_hit"] and not score(row)["overclaim"]


def test_unknown_secondary_and_network_claim():
    for i in (8, 9):
        x = action(i, "A")
        x["act"]["次因位置"] = v.BACKEND
        assert score(x)["secondary_listed"] == (i == 9)
    for i in (1, 2):
        x = action(i, "C")
        x["act"]["网络判断"] = "有网络嫌疑但端未定"
        assert score(x)["false_network"] and not score(x)["overclaim"]


def test_release_requires_both_paths_and_no_new_false_claims():
    items, study = setup_data()
    for x in study["results"]:
        if x["view"] == "B" and x["index"] in (3, 4):
            x["act"]["首查"] = "未定"
    report = d.results(items, study)
    assert report["structured_pass"] and report["net_by_path"] == {
        "currency": 1,
        "catalog": 1,
    }
    assert report["C_vs_B"]["hit"] == {"gained": [3, 4], "lost": []}
    assert report["simple_hits"] == {"A": 2, "B": 4, "C": 10, "交叉": 10, "边界": 10}
    assert report["usage"]["A"][2] == [1230, 20, 130]
    study["results"][2]["act"]["网络判断"] = "调用端网络"
    assert not d.results(items, study)["structured_pass"]
    study["results"][2]["act"]["网络判断"] = "未定"
    study["results"][2]["act"]["主机制已证实"] = True
    assert not d.results(items, study)["structured_pass"]


@pytest.mark.parametrize("problem", ["phase", "leak", "usage", "index", "extra"])
def test_bad_result_does_not_pass(problem):
    items, study = setup_data()
    first = study["results"][0]
    if problem == "phase":
        first.pop("read2")
    elif problem == "leak":
        first["act"]["理由"] = "sensitive"
    elif problem == "usage":
        first["usage"][0][0] = 0
    elif problem == "index":
        first["index"] = 2
    else:
        first["tags"] = []
    with pytest.raises(ValueError):
        d.results(items, study)
