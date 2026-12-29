import json
from collections import Counter

import pytest

from scripts import history_form as t
from scripts.holmes_pilot import FORMAT_V4


def test_only_one_format_in_each_condition():
    paper = {"ticket": "ticket " + FORMAT_V4 + " end", "body": "source"}
    for arm in t.ARMS:
        msg = t.prompt(paper, arm)
        record = json.loads(msg.splitlines()[-1])
        assert record["正文"] == "source"
        ticket = record["工单"]
        assert ticket == f"ticket {t.variant(arm)} end"
        for field, insert in t.EXTRA.items():
            assert (insert in ticket) == (arm == field)
            ticket = ticket.replace(insert + "\n", "")
        assert (t.RULE in ticket) == (arm == "scope")
        assert ticket.replace(t.RULE, "") == paper["ticket"]
    with pytest.raises(ValueError):
        t.prompt(dict(paper, ticket=FORMAT_V4 * 2), "notes")


def test_paired_repeats_and_scope():
    roles = {
        (c, a): {"ticket": FORMAT_V4, "body": "test"}
        for c in t.screen.CASES
        for a in t.screen.old.AUTHORS.values()
    }
    tasks = t.tasks(roles)
    jobs = t.design()
    assert tasks.keys() == jobs.keys() and len(tasks) == 96
    assert len(set(jobs.values())) == 96
    assert Counter(tasks.values()) == {
        t.prompt(next(iter(roles.values())), a): 24 for a in t.ARMS
    }
    assert set(t.CPU) & t.history_links.REVEAL.keys() == {"22"}
    for k in range(0, 96, 4):
        cells = list(jobs.values())[k : k + 4]
        assert len({c[0] for c in cells}) == 1
        assert {c[1] for c in cells} == set(t.ARMS)
        assert {c[2] for c in cells} == {1 + k // 48}


def test_identical_content_has_identical_mask():
    common = {
        "root_causes": [],
        "not_causes": [{"object": "x", "why": "y"}],
        "explanation": "text",
        "unexplained": [],
    }
    expected = t.masked({**common, "unexplained": ["note"]})
    for arm in t.EXTRA:
        inp = {"text": "```json\n" + json.dumps({**common, arm: ["note"]}) + "\n```"}
        assert t.masked(t.content(inp, arm)) == expected
        with pytest.raises(ValueError):
            t.content(inp, "base")
        with pytest.raises(ValueError):
            t.content({"text": json.dumps(common)}, arm)
    with pytest.raises(ValueError):
        t.content(
            {"text": json.dumps({**common, "root_causes": [{"object": "x"}]})}, "base"
        )
