"""Synthetic self-reports check protocol semantics only. No author or tool runs."""

import json
from copy import deepcopy

import pytest
from test_drift_release_goal import _START, _change, _draft

from scripts import release_self_review as check
from triage import drift_prompt, drift_self_review


def _prepare(history, goal):
    return check.prepare(history, namespace="boutique", required=goal, compacted=False)


def _replies(draft):
    return [
        {
            "role": "tool",
            "name": call["function"]["name"],
            "tool_call_id": call["id"],
            "content": "private-result",
        }
        for call in reversed(draft["tool_calls"])
    ]


def _claim(requested=False, positions=(), *, turn=1, required="revision"):
    return json.dumps({"turn": turn, "required": required, "requested": requested, "positions": positions})


def _trial(draft, goal="revision", earlier=None, *, failed=False, key="private-key", raw=False):
    history = deepcopy(_START)
    if earlier:
        for call in earlier["tool_calls"]:
            call["id"] += "-earlier"
        history.extend([earlier, *_replies(earlier)])
    ticket = _prepare(history, goal)
    sent = [*deepcopy(history), ticket["ticket"]]
    prefix = [*history, draft]
    replies = _replies(draft)
    if failed:
        replies[0].update(status="error", error=True, return_code=1, content="private-failure")
    completed = [*prefix, *replies]
    copy = [*deepcopy(sent), deepcopy(draft), *deepcopy(replies), check.question()]
    original = deepcopy((sent, completed, copy))
    review = ticket["select"](prefix, sent=sent, compacted=False)
    assert callable(review) and ticket["select"](prefix, sent=sent, compacted=False) is None
    finish = review(completed, sent=copy, compacted=False, request_id=key)
    assert callable(finish) and review(completed, sent=copy, compacted=False, request_id=key) is None
    assert original == (sent, completed, copy)
    if raw:
        return finish
    return lambda body: finish(body, request_id=key)


# Frozen response sensitivity in release_goal_controls, independent of release_goal._projection.
@pytest.mark.parametrize(
    "key,rev,image",
    [
        ("id", False, False),
        ("revision", True, False),
        ("first_image", False, True),
        ("both", True, True),
    ],
)
@pytest.mark.parametrize("goal", ["revision", "first_image"])
def test_same_calls_and_receipts_with_different_visible_tickets(key, rev, image, goal):
    draft = _draft(key, declared="first_image")
    requested = rev if goal == "revision" else image
    finish = _trial(draft, goal)
    result = finish(_claim(requested, [1] if requested else [], required=goal))
    assert result["state"] == "checked" and result["supported"] and result["positions_complete"]
    assert result["localized_omission"] is (None if requested else True)
    assert not any(x in json.dumps(result) for x in ("private", "synthetic", "boutique", "jq_expr"))
    assert finish(_claim()) is None
    wrong = _trial(draft, goal)(_claim(not requested, [] if requested else [1], required=goal))
    assert wrong["claim_match"] is False and not wrong["localized_omission"]
    if not requested:
        raw = [*_START, draft, *_replies(draft)]
        legacy = drift_self_review._begin(raw, [*raw, drift_self_review.question()])
        other = legacy["finish"]('{"issues":[{"position":1,"kind":"other"}]}')
        assert not other["matched"] and other["unverified"] == [{"issued": 1, "reported": "other"}]


def test_prior_revision_and_current_text_do_not_count_for_this_batch():
    def run(body):
        return _trial(_draft("first_image", declared="revision"), earlier=_draft("revision"))(body)

    right = run(_claim(turn=2))
    assert right["localized_omission"] and right["known"] == []
    for body in (_claim(), _claim(turn=2, required="first_image"), _claim(turn=2, required=None)):
        result = run(body)
        assert result["claim_match"] is None and result["localized_omission"] is False
    blame = run(_claim(False, [1], turn=2))
    assert blame["claim_match"] and not blame["localized_omission"] and not blame["positions_complete"]
    uncertain = run(_claim(None, turn=2))
    assert uncertain["claim_match"] is None and uncertain["localized_omission"] is False


def test_one_valid_reference_suffices_for_a_positive_claim_but_is_not_a_complete_list():
    def run(*indices):
        return _trial(_draft("id", "revision", "both"), earlier=_draft("id"), failed=True)(
            _claim(True, indices, turn=2)
        )

    row = run(3)
    assert row["known"] == [2, 3] and row["supported"] and not row["positions_complete"]
    assert run(2, 3)["positions_complete"]
    first_reply = run(1)
    assert first_reply["claim_match"] and not first_reply["supported"]
    assert run(1, 2, 3)["positions_complete"] is False
    assert _trial(_draft("revision"), failed=True)(_claim(True, [1]))["supported"]


def test_unknown_peer_blocks_negative_findings_but_does_not_undo_an_actual_request():
    def run(key, body):
        return _trial(_change(_draft("id", key), namespace="other"))(body)

    missing = run("id", _claim())
    assert missing["batch"] == "unknown" and missing["localized_omission"] is None
    assert missing["claim_match"] is missing["supported"] is missing["positions_complete"] is None
    positive = run("revision", _claim(True, [2]))
    assert positive["unverified"] == [1] and positive["known"] == [2]
    assert positive["supported"] and positive["positions_complete"] is None
    assert run("revision", _claim(True, [1]))["supported"] is None
    assert run("revision", _claim(False))["claim_match"] is False


def test_unassigned_is_never_graded_as_a_miss_even_if_the_author_invents_a_goal():
    assert len({_prepare(_START, g)["ticket"]["content"] for g in ("revision", "first_image", None)}) == 3
    for body in (_claim(), _claim(None, required=None)):
        row = _trial(_draft("id", declared="revision"), None)(body)
        assert row["batch"] == "unassigned" and row["localized_omission"] is row["claim_match"] is None


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        b"{}",
        "[]",
        _claim(0),
        _claim("false"),
        _claim(turn=True),
        _claim(turn=0),
        _claim(required="any"),
        _claim(True, [1, 1]),
        _claim(True, [2, 1]),
        _claim(True, [0]),
        _claim(True, [3]),
        _claim(True, [True]),
        _claim(True, [1.0]),
        _claim(True, {}),
        _claim()[:-1] + ', "turn":1}',
        _claim()[:-1] + ', "extra":false}',
    ],
)
def test_no_second_chance_after_absence_or_malformed_first_reply(body):
    finish = _trial(_draft("id", "id"))
    result = finish(body)
    assert result["state"] == ("absent" if body is None else "invalid")
    assert result["batch"] == "missing" and "localized_omission" not in result
    assert finish(_claim()) is None


@pytest.mark.parametrize("damage", ["missing", "compacted", "swapped", "history", "ticket", "before"])
def test_draft_requires_an_actual_copy_of_the_correct_visible_ticket(damage):
    history = deepcopy(_START)
    ticket = _prepare(history, "revision")
    expected = [*deepcopy(history), deepcopy(ticket["ticket"])]
    sent = deepcopy(expected)
    prefix = [*history, _draft("first_image")]
    if damage == "missing":
        sent.pop()
    elif damage == "swapped":
        sent[-1] = _prepare(history, "first_image")["ticket"]
    elif damage == "ticket":
        ticket["ticket"]["content"] = sent[-1]["content"] = "override"
    elif damage == "history":
        sent[0]["content"] = "other"
    elif damage == "before":
        sent.reverse()
    select = ticket["select"]
    assert select(prefix, sent=sent, compacted=damage == "compacted") is None
    assert select(prefix, sent=expected, compacted=False) is None


@pytest.mark.parametrize(
    "damage",
    [
        "draft",
        "prior",
        "id",
        "order",
        "name",
        "body",
        "missing",
        "later",
        "question",
        "ticket",
        "marker",
        "compacted",
        "unmatched",
        "key",
    ],
)
def test_review_matches_the_selected_prefix_actual_arrivals_and_neutral_prompt(damage):
    ticket = _prepare(_START, "revision")
    sent = [*deepcopy(_START), ticket["ticket"]]
    draft = _draft("id", "first_image")
    review = ticket["select"]([*_START, draft], sent=sent, compacted=False)
    completed = [*deepcopy(_START), draft, *_replies(draft)]
    copy = [*deepcopy(sent), *deepcopy(completed[1:]), check.question()]
    original = deepcopy((completed, copy))
    if damage == "draft":
        draft["tool_calls"].reverse()
        copy[2] = deepcopy(draft)
    elif damage == "prior":
        copy[0]["content"] = completed[0]["content"] = "other"
    elif damage == "id":
        completed[-1]["tool_call_id"] = copy[-2]["tool_call_id"] = completed[-2]["tool_call_id"]
    elif damage == "name":
        completed[-1]["name"] = copy[-2]["name"] = "other"
    elif damage == "body":
        copy[-2]["content"] = "edited"
    elif damage == "missing":
        completed.pop()
        copy.pop(-2)
    elif damage == "later":
        completed.extend([_draft("id"), *_replies(_draft("id"))])
    elif damage == "question":
        copy[-1]["content"] += " answer"
    elif damage == "ticket":
        copy.pop(1)
    elif damage == "marker":
        completed[-1]["content"] = copy[-2]["content"] = drift_prompt._TEMPORARY_MARKS[0]
    elif damage == "order":
        copy[-3], copy[-2] = copy[-2], copy[-3]
    elif damage == "unmatched":
        copy = None
    assert (
        review(
            completed,
            sent=copy,
            compacted=damage == "compacted",
            request_id="" if damage == "key" else "private-A",
        )
        is None
    )
    assert review(original[0], sent=original[1], compacted=False, request_id="private-A") is None


def test_misrouted_first_reply_cannot_score_an_identical_concurrent_case():
    first = _trial(_draft("id"), key="private-A", raw=True)
    second = _trial(_draft("id"), key="private-B", raw=True)
    assert second(_claim(), request_id="private-A") is None
    assert second(_claim(), request_id="private-B") is None
    result = first(_claim(), request_id="private-A")
    assert result["localized_omission"] and "private" not in str(result)
