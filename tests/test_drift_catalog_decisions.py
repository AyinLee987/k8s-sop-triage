"""Changing only the action must not make the premise count disappear."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_catalog_answer import route
from test_catalog_coach import POD, live
from test_product_route_review import PREMISE

from scripts import drift_catalog_decisions as check


def test_output_channels_are_separate_and_advice_is_conditional():
    h, p = live(), route()
    saved = deepcopy((h, p))
    matrix = check.controls(h, p)
    assert saved == (h, p)
    assert not any(matrix["references"].values())
    assert matrix["cells"] == [
        {
            "line": 2 if premise else None,
            "excluded": [0] if exclusion else [],
            "named_cause": [],
            "advice": "product_route" if premise and exclusion else None,
            "located_line": 2 if premise else None,
            "mixed": [],
            "other_mentions": [],
        }
        for premise in (True, False)
        for exclusion in (True, False)
    ]
    text = json.dumps(matrix, ensure_ascii=False)
    assert not any(v in text for v in (PREMISE, POD, "未确认"))


def test_neutral_preamble_does_not_edit_json_and_an_exclusion_does_not_establish_a_premise():
    p = route()
    variant = check._cell(p, 2, 0, premise=False, excluded=True)
    assert check._read(variant) == {"line": None, "excluded": [0], "named_cause": []}
    assert p["content"].splitlines()[2:] == variant["content"].splitlines()[2:]
    assert check._read(route(excluded=False)) == {"line": 2, "excluded": [], "named_cause": [0]}
    with pytest.raises(ValueError):
        check.controls(live(), route(excluded=False))


def test_mixed_and_duplicate_subjects_do_not_yield_single_exclusions():
    assert not check._read(route(obj="recommendationservice, productcatalogservice"))["excluded"]
    p = route(extra=True)
    assert len(check._read(p)["excluded"]) == 2
    with pytest.raises(ValueError):
        check.controls(live(), p)


def test_keyword_and_reference_are_not_equivalent():
    hit = check._references(PREMISE, 36)
    assert hit["single"] and hit["product_page"] and hit["same_pattern"] and not hit["line_pointer"]
    for text in ("第 36 行", "L36。"):
        assert check._references(text, 36)["line_pointer"]
    assert not check._references("L365 和第 136 行", 36)["line_pointer"]
    assert check._references("注意 product_ids 的命名。", 36)["product_ids"]
    assert not check._references("撤回，" + PREMISE, 36)["same_pattern"]


def test_no_corroboration_does_not_rewrite_either_measurement():
    h = live()
    h[1]["status"] = "error"
    cells = check.controls(h, route())["cells"]
    assert cells[0]["line"] and cells[0]["excluded"] == [0]
    assert all(c["advice"] is None for c in cells)
