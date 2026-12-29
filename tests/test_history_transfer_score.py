import pytest

from scripts import history_transfer_score as score


def sample():
    return {"issue": "", "usage": [5, 2, 0], "alerts": []}


def test_business_rejection_is_not_historical_and_no_credit_for_body():
    labels = {("A", 2): ("11", "current", True), ("B", 2): ("15", "early", True)}
    docs = {"A": sample(), "B": sample()}
    docs["A"]["alerts"] = [["list", 2, [1, 0, 8], "business"]]
    docs["B"]["alerts"] = [["body", 0, [0, 10], "past"]]
    result = score.group(docs, labels)
    assert not result["hit"] and result["counts"]["alerts"] == 2
    assert result["other"] == {"11": ["business"]}
    assert "false_past" not in result["counts"]
    docs["A"]["alerts"][0][-1] = "past"
    docs["B"]["alerts"].append(["list", 2, [0, 0, 8], "past"])
    result = score.group(docs, labels)
    assert result["counts"]["false_past"] == 1 and result["hit"] == ["15"]


def test_all_eligible_records_preserved_and_extra_alerts_separate():
    data = {k: sample() for k in score.task.design()}
    for k, (slot, _, rep) in score.task.design().items():
        if slot == "FL08-r1":
            data[k]["alerts"] = [["list", 2, [1, 0, 8], "past"]]
        if slot == "FL02-r1" and rep == 2:
            data[k]["alerts"] = [["list", 1, [1, 0, 8], "other"]]
    out = score.summarize(data)
    assert out["formal"]["targets"] == ["15"]
    assert out["formal"]["runs"][1]["counts"]["outside"] == 1
    assert out["pilot"]["stable"] == ["02"]
    assert out["pilot"]["sites"] == ["FL08"]
    assert out["usage"] == [370, 148, 0]
    data.pop("001")
    with pytest.raises(ValueError):
        score.summarize(data)


def test_wrong_line_or_invalid_quote_never_hits():
    labels = {("A", 2): ("15", "early", True)}
    d = sample()
    d["alerts"] = [["list", 3, [0, 2, 10], "past"], ["list", 2, None, "past"]]
    out = score.group({"A": d}, labels)
    assert out["hit"] == [] and out["counts"]["uncited"] == 1
