from collections import Counter
from copy import deepcopy

import pytest

from scripts import unprompted_exclusion as u


def test_roster():
    data = u.h.get(u.a.DOC)
    jobs = u.roster(data)
    c = Counter(x for x, i in jobs.values())
    assert len(jobs) == 40 and len(c) == 20 and set(c.values()) == {2}
    assert u.TARGETS <= set(c)
    assert all(data["labels"][x]["source"] == "holmes" for x in c)
    # No service hints in the request.
    assert not any(
        token in u.ASK
        for token in (
            *u.q.SERVICES,
            "邮件",
            "目录",
            "货币",
            "清车",
            "购物车",
            "FV",
            "FL",
        )
    )
    assert "服务" in u.ASK and u.SCHEMA["properties"]["warnings"]["items"][
        "properties"
    ]["service"] == {"type": "string"}


def claim():
    return {
        "service": "cartservice",
        "quote": "不涉及这次异常",
        "gap": "局部数据",
        "request": "请核查另一段",
    }


def test_exact_quote_and_unknown_service():
    a = claim()
    raw = {"warnings": [a]}
    assert u.inspect("不涉及这次异常", raw)[0]["location"][:2] == [0, 7]
    a["service"] = "cartservice / emailservice"
    row = u.inspect("不涉及这次异常" * 2, raw)[0]
    assert row["location"] == "multiple" and row["service"] is None
    with pytest.raises(ValueError):
        u.inspect("missing", {"warnings": [a] * 4})


def test_blind_sample_does_not_use_reasons_or_grades():
    screen = {"rows": [{"C": ["cartservice"]}]}
    s = min(u.TARGETS)
    jobs = {str(i): ["other" if i else s, 1] for i in range(15)}
    rows = {
        j: {
            "marks": [
                {"service": k, "location": None, "request": "x"}
                for k in ("cartservice", "emailservice")
            ]
        }
        for j in jobs
    }
    data = {"papers": {i: {"list": screen} for i in (s, "other")}}
    first = u.blind({"rows": rows, "jobs": jobs}, data)
    assert len(first) == 12
    assert sum(i == 1 for j, i in first.values()) == 1
    assert sum(j == "0" for j, i in first.values()) == 2
    changed = deepcopy(rows)
    for v in changed.values():
        for rec in v["marks"]:
            rec["request"] = "changed"
    assert u.blind({"rows": changed, "jobs": jobs}, data) == first
