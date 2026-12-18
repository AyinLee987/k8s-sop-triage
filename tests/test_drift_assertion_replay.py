"""Exercise the replay gates on synthetic uncompressed prefixes, never an SDK client."""

from copy import deepcopy

import pytest
from test_cart_request_review import messages
from test_decision_assertion import CODE, _claim, _page, pair

from scripts import drift_assertion_replay as trial


def _example():
    h = messages(
        _page(pair("private-quiet", **{CODE: 503})[1]),
        _page(*pair("private-failed")),
        _page(pair("private-error-only")[0]),
    )
    h[0]["tool_calls"] += h.pop(2)["tool_calls"]
    h[1], h[2] = h[2], h[1]
    h.append({"role": "assistant", "content": "private answer"})
    return h


def test_only_first_issued_eligible_page_is_used_once_per_synthetic_decision():
    h = _example()
    before = deepcopy(h)
    changed, edits, claims, counts = trial._plan(h)
    assert h == before and changed != h
    assert set(claims) == {2} and claims[2]["issued"] == 1 and claims[2]["claim"] == "some"
    assert set(edits) == {2, 3} and set(edits[2]) == {1, 2} and set(edits[3]) == {3}
    assert counts["labeled_before_submission"] == 1 and counts["candidate_pages"] == 3
    assert counts["synthetic_claims"] == 1 and counts["labeled_pages"] == 3
    assert changed[3]["content"] == _claim(1, "some")
    h[3]["content"] = changed[3]["content"]
    assert h == changed
    assert trial.decision_assertion.check(changed[:4], compacted=False) == claims[2]
    original, labels, errors, stats = trial._plan(h, limit=1)
    assert original == h and labels == errors == {} and stats["over_budget_turns"] == 2


def test_only_recent_replies_are_labeled_and_never_reordered():
    h = _example()
    _, edits, _, _ = trial._plan(h)
    prefix = deepcopy(h[:3])
    ids = {m["id"]: i for i, m in enumerate(h[0]["tool_calls"], 1)}
    for i in (1, 2):
        prefix[i]["content"] += edits[2][3 - i]
    trial._verify(h[:3], prefix, ids, edits[2])
    prefix[1], prefix[2] = prefix[2], prefix[1]
    with pytest.raises(ValueError):
        trial._verify(h[:3], prefix, ids, edits[2])
    with pytest.raises(ValueError):
        trial._verify(h[:3], prefix, ids, {})
    with pytest.raises(ValueError):
        trial._verify(h[:1], h[:1], ids, edits[2])


@pytest.mark.parametrize("mode", ["ok", "early", "lost", "field", "submission", "length"])
def test_seen_assertion_must_persist_from_the_actual_decision_only(mode):
    expected = {2: {"turn": 2, "issued": 1, "state": "refuted"}}
    issue = deepcopy(expected[2])
    data = [({"turn": 1, "state": "missing"}, None), (issue, issue), (None, issue)]
    if mode == "early":
        data[0] = (data[0][0], issue)
    if mode == "lost":
        data[-1] = (None, None)
    if mode == "field":
        issue["issued"] = True
    if mode == "submission":
        data[-1] = (issue, issue)
    if mode == "length":
        data.pop()
    if mode == "ok":
        trial._check(data, expected, 3)
    else:
        with pytest.raises(ValueError):
            trial._check(data, expected, 3)


def test_shared_instruction_allows_an_over_budget_batch_without_changing_chosen_source():
    h = _example()
    original, _, existing, _ = trial._plan(h)
    _, old_edits, old_claims, _ = trial._plan(h, limit=600)
    changed, edits, claims, stats = trial._plan(h, limit=600, compact_labels=True)
    assert 2 not in old_edits and not old_claims
    assert list(edits[2]) == [2, 1]
    assert stats["labeled_turns"] == 2 and claims == existing
    assert changed == original and "issued=N" in edits[2][1] and "issued=N" not in edits[2][2]
