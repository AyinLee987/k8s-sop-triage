"""Keep standalone public evidence, and never infer an action from an ambiguous name."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_catalog_answer import PREMISE, draft, live, route

from scripts import drift_catalog_decisions
from triage import catalog_answer, decision_drift, decision_terminal


def _variant(*args, **kwargs):
    return drift_catalog_decisions._cell(route(), 2, 0, *args, **kwargs)


@pytest.mark.parametrize(
    "p", [_variant(premise=True, excluded=False), route(excluded=False), route(obj="frontend")]
)
def test_preamble_can_still_be_checked_after_the_exclusion_is_removed(p):
    h = live()
    saved = deepcopy([h, p])
    assert catalog_answer.review(h, p) is None
    issue = decision_terminal.review(h, p, 4)
    assert issue["kind"] == "check_recommendation_product_route" and issue["prior"] == [1, 2, 3]
    assert issue["check"]["related"] is None and issue["check"]["line"] == 2
    text = decision_terminal.describe(issue)
    assert "只涉及正文" in text and "None" not in text and "not_causes" not in text and PREMISE not in text
    result = decision_drift.locate([*h, p], compacted=False)
    assert result["terminal"] == issue and not decision_drift.actions(result)
    assert [h, p] == saved


def test_retracted_sentence_and_unsupported_releases():
    h = live()
    p = _variant(premise=True, excluded=False)
    for s in ("原文 " + PREMISE, "假设" + PREMISE, "撤回" + PREMISE, PREMISE + "\n无法确定，已有更正。"):
        assert not decision_terminal.review(h, {**p, "content": p["content"].replace(PREMISE, s)}, 4)
    assert not decision_terminal.review(h, _variant(premise=False, excluded=False), 4)
    assert not decision_terminal.review(h, draft("更正上述结论", body=PREMISE, obj="frontend"), 4)
    for i in (1, 3, 5):
        bad = deepcopy(h)
        bad[i]["status"] = "error"
        assert not decision_terminal.review(bad, p, 4)
    h[1]["content"] = h[1]["content"].replace("v0.10.3", "v1.0.0")
    assert not decision_terminal.review(h, p, 4)


@pytest.mark.parametrize(
    "p",
    [
        route(extra=True),
        route(obj="other/service/recommendationservice"),
        route(obj="recommendationservice, cartservice"),
        route(obj="frontend（recommendationservice）"),
        route(obj="推荐服务和其他依赖"),
    ],
)
def test_ambiguous_target_cannot_start_a_standalone_check(p):
    assert not decision_terminal.review(live(), p, 4)


def test_earlier_mixed_exclusion_and_renumbering_are_kept_separate():
    p = route()
    rep = drift_catalog_decisions.cart_claim._report(p)
    rep["not_causes"].insert(0, {"object": "recommendationservice, frontend", "why": "待确认"})
    p["content"] = (
        p["content"].split(chr(96) * 3)[0]
        + chr(96) * 3
        + "json\n"
        + json.dumps(rep, ensure_ascii=False)
        + "\n"
        + chr(96) * 3
    )
    m = drift_catalog_decisions.controls(live(), p)
    assert m["mixed"] == [0] and len(m["cells"]) == 8
    a, b, _, _, c, d, _, _ = m["cells"]
    assert a["excluded"] == [1] and b["excluded"] == [] and b["mixed"] == [0]
    assert b["line"] == 2 and b["located_line"] is None
    assert c["excluded"] == [0] and c["mixed"] == []
    assert d["located_line"] == 2 and d["advice"] is None


@pytest.mark.parametrize("obj", ["frontend（recommendationservice）", "recommendationservice (frontend)"])
def test_mention_in_an_aside_does_not_make_it_a_group(obj):
    assert drift_catalog_decisions._other_mentions({"not_causes": [{"object": obj}]}) == {
        "mixed": [],
        "other_mentions": [0],
    }
