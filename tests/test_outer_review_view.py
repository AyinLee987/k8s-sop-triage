import json

from scripts import outer_review_view as view


def test_omits_evidence_and_retains_missing_records():
    panels = {
        "t051": {
            "接口": "test",
            "前窗": {"追踪总数": 2, "上下界": [1, 1]},
            "后窗": {"追踪总数": 1, "上下界": [0, 1]},
        }
    }
    value = {
        "service": "test",
        "dispatch": "hold",
        "sha": "private",
        "evidence": "private",
    }
    base = {"panels": panels, "stages": {"one": {"jobs": {"001": ["t051", "B"]}}}}
    history = (
        {"t051": value},
        {"t051": None},
        {"t051": value},
        {"t051": "test"},
        ["t051"],
    )
    replies = {"t051": {"A": value, "B": None, "C": value}}
    data = view.project(
        base, history, replies, {"001": {"first_tool": "request_user_input_async"}}
    )
    item = data[0]
    assert item["issues"] == {"B": "追问后未通过审计"}
    assert item["second"] is None and item["one"]["B"] is None
    assert "private" not in str(data)


def test_all_visible_choices_match_scored_comparisons():
    html = view.DOC.read_text(encoding="utf8")
    assert view.render() == html
    assert "default-src 'none'" in html and "fetch(" not in html
    data, end = json.JSONDecoder().raw_decode(html.split("const data=", 1)[1])
    assert end > 0 and len(data) == 13
    assert [v["id"] for v in data if not v["second"]] == ["t051"]
    score = view.result.verified()["score"]
    for name, flag in [("eligible", True), ("rest", False)]:
        rows = [v for v in data if v["eligible"] is flag]
        common = [v for v in rows if v["one"]["B"] and v["one"]["C"]]
        metrics = score[name]["one"]["C_vs_B"]
        assert len(common) + len(metrics["unpaired"]) == len(rows)
        for a, b, key in (("C", "B", "gain"), ("B", "C", "loss")):
            assert [
                r["id"]
                for r in common
                if r["one"][a]["service"] == r["target"] != r["one"][b]["service"]
            ] == metrics["service"][key]
