"""A page-level example never stands in for all newly visible quote failures."""

from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_decision_quote_check import _review
from test_quote_targets import pair
from test_visible_failures import CODE

from scripts import quote_batch_trial as lab
from triage import decision_review


@pytest.mark.parametrize("count", [1, 2, 8, 38, 64])
@pytest.mark.parametrize("together", [False, True])
@pytest.mark.parametrize("answer", [True, False])
def test_citations_preserve_one_pair_per_request(count, together, answer):
    items = [pair(n) for n in range(count)]
    if together:
        page = _page(*(x[0] for x in items), *(x[1] for x in items), omitted=7)
        expected = [[i + 1, i + count + 1] for i in range(count)]
    else:
        page = _page(*(line for chunk in items for line in chunk))
        expected = [[2 * i + 1, 2 * i + 2] for i in range(count)]
    note = _review(messages(page), answer)
    assert len(note["caller"]) == 1
    assert note["new_pairs"]["count"] == count
    assert note["new_pairs"]["pages"] == [{"issued": 1, "lines": expected}]
    assert note["receiver"] == note["method_entry"] == "unknown"
    assert "逐笔" in note["new_pairs"]["advice"]


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_returns_keep_first_issue_and_other_new_pairs(reverse):
    a, b, c = pair(1), pair(2), pair(3)
    one, x, two, y = messages(_page(*a, *b), _page(*a, *c))
    one["tool_calls"].extend(two["tool_calls"])
    note = _review([one, *([y, x] if reverse else [x, y])])
    assert note["new_pairs"]["count"] == 3
    assert note["new_pairs"]["pages"] == [
        {"issued": 1, "lines": [[1, 2], [3, 4]]},
        {"issued": 2, "lines": [[3, 4]]},
    ]


def test_a_later_copy_is_not_another_new_target():
    a, b = pair(1), pair(2)
    prefix = messages(_page(*a), _page(*a), _page(*a, *b))
    assert "new_pairs" not in _review(prefix[:4])
    assert _review(prefix)["new_pairs"]["pages"] == [{"issued": 3, "lines": [[3, 4]]}]
    assert _review(prefix[:2])["new_pairs"]["count"] == 1


def test_later_success_can_veto_an_earlier_pair_without_rewriting_that_turn():
    a, b = pair(1), pair(2)
    prefix = messages(_page(*a), _page({**a[1], CODE: 200}, *a, *b))
    assert _review(prefix)["new_pairs"]["pages"] == [{"issued": 2, "lines": [[4, 5]]}]
    assert _review(prefix[:2])["new_pairs"]["count"] == 1


@pytest.mark.parametrize(
    "case",
    ["call", "turn", "count", "entry", "receiver", "duplicate", "order", "error", "complete", "type", "omit"],
)
def test_controlled_dispatch_cannot_use_substituted_coordinates(case, monkeypatch):
    prefix = messages(_page(*pair(1), *pair(2)))
    first = lab._positions(prefix)
    assert len(first) == 2
    result = deepcopy(decision_review.review([*prefix, {"role": "assistant", "content": "pending"}]))
    check = result["quote_check"]
    group = check["new_pairs"]
    page = group["pages"][0]
    if case == "call":
        page["issued"] = 2
    if case == "turn":
        check["decision"] = 3
    if case == "count":
        group["count"] = 1
    if case == "entry":
        check["method_entry"] = "known"
    if case == "receiver":
        check["receiver"] = "known"
    if case == "duplicate":
        group["pages"].append(deepcopy(page))
    if case == "order":
        page["lines"].reverse()
    if case == "error":
        page["lines"][0][0] += 1
    if case == "complete":
        page["lines"][1][1] += 1
    if case == "type":
        page["lines"][0][0] = True
    if case == "omit":
        page["lines"].pop()
    monkeypatch.setattr(decision_review, "review", lambda _messages: result)
    with pytest.raises(ValueError):
        lab._positions(prefix)
