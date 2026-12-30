import json

import pytest

from scripts import exclusion_reading as q


def test_screen_blinds_the_service_subset_case_and_turn():
    reports = {
        "FL04-r2": {"text": "甲", "turn": 19},
        "N008": {"text": "乙", "turn": None},
    }
    t = q.stage(reports)
    assert t.seal() == q.stage(dict(reversed(list(reports.items())))).seal()
    assert len(t.jobs) == 4 and t.model == "gpt-6.3-astra"
    assert sorted(t.jobs.values()) == [
        ["FL04-r2", 1],
        ["FL04-r2", 2],
        ["N008", 1],
        ["N008", 2],
    ]
    for j, msg in t.prompts.items():
        p = json.loads(msg.removeprefix(q.ASK))
        assert sorted(p["全站服务"]) == list(q.SERVICES)
        s = t.jobs[j][0]
        assert p["答卷"] == reports[s]["text"] and s not in msg
        assert set(p) == {"全站服务", "答卷"}
    with pytest.raises(ValueError):
        q.prompt("乙", q.SERVICES[:-1])


def test_same_length_mask_and_forbidden_labels():
    x = "中文 sop-lab-2 10.244.0.5 a@b.net。购物车。"
    y = q.mask(x)
    assert x.index("购物车") == y.index("购物车") and len(x) == len(y)
    assert "sop-lab" not in y and "10.244" not in y and "@" not in y
    assert q.mask(y) == y
    with pytest.raises(ValueError):
        q.mask("FL08")


def test_keep_nonunique_and_unmatched_quotes_distinct_from_empty_counter():
    line = "仅排除网络影响。"
    text = line + line + "改动无贡献，继续观察。"
    assert q.locate(text, line) == "multiple"
    assert q.locate(text, "改动无贡献，")[:2] == [16, 22]
    assert q.locate(text, "无此故障原因") == "absent"
    assert q.locate(text, "贡献") == "length" and q.locate(text, "") == "length"
    assert q.locate(text, "", optional=True) is None


def test_one_independent_row_for_each_target_and_mechanism():
    line = "首项和次项均排除。"
    later = "次项仍有网络嫌疑。"
    claims = [
        {"service": s, "kind": k, "quote": line, "counter": c}
        for s, k, c in [
            ("cartservice", "whole", ""),
            ("frontend", "network", later),
            ("frontend", "limited", ""),
        ]
    ]
    t = q.stage({"N001": {"text": line + later}})
    labels = t.decode("001", {"claims": claims})
    assert len(labels) == 3 and labels[0][2] == labels[1][2]
    assert labels[0][3] is None and labels[1][3][:2] == [len(line), len(line + later)]
    assert line not in q.h.encode(labels)
    assert t.decode("001", {"claims": []}) == []
    claims[0]["service"] = "unknown"
    with pytest.raises(ValueError):
        t.decode("001", {"claims": claims})
