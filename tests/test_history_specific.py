import json
from collections import Counter

import pytest

from scripts import history_specific as check
from scripts.holmes_pilot import FORMAT_V4


def test_pair_three_independent_views_by_draft_twice():
    plan = check.design()
    assert plan == check.design()
    assert len(plan) == 216
    cells = list(plan.values())
    assert len(set(cells)) == 216
    for j in range(0, 216, 3):
        group = cells[j : j + 3]
        assert len({v[0] for v in group}) == 1
        assert {v[1] for v in group} == set(check.ARMS)
        assert {v[2] for v in group} == {1 + j // 108}
    assert Counter(v[0] for v in cells) == {f"{i:02}": 6 for i in range(1, 37)}


def test_same_ticket_same_original_rule_no_temporal_hint_in_generic_prompts():
    paper = {
        "ticket": "工单前文" + FORMAT_V4 + "后文",
        "body": "正文",
        "list": [{"cause": "示例"}],
    }
    for arm in check.ARMS:
        packet = check.prompt(paper, arm)
        task = check.request(arm)
        assert packet.startswith(task + "\n")
        assert json.loads(packet[len(task) :]) == {
            "工单": paper["ticket"],
            "正文": paper["body"],
            "根因表": paper["list"],
        }
        assert all(x in task for x in (check.TASK, check.OUTPUT))
        assert ("采样" in task) == (arm == "specific")
        assert ("对这次症状有影响的原因" in task) == (arm == "rule")
        if arm == "rule":
            assert task.split(check.FOCUS)[1].splitlines()[0] in FORMAT_V4
        assert check.inspect(paper, arm, {"alerts": []}) == []


@pytest.mark.parametrize("bad", ["", FORMAT_V4 * 2])
def test_abort_without_exactly_one_template(bad):
    with pytest.raises(ValueError):
        check.prompt({"ticket": bad}, "open")
