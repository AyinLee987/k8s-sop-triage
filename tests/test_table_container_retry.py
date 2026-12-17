"""A previous out-of-bounds result is visible evidence for review, never a forecast."""

import json
from copy import deepcopy

import pytest
from test_dispatch_recheck import _LABEL
from test_dispatch_secondary import _check, _verify
from test_query_comparison import entry
from test_table_columns import _IMAGE, _IMAGE_ERROR, _NAME, _SECOND, _table
from test_table_dispatch import _plan, _prefix
from test_timeline_dispatch import _project
from test_tool_localization_query import _raw

from scripts import dispatch_review as cli
from scripts import review_queue
from triage import dispatch_draft, dispatch_review

_ORIGINAL = f"{_NAME},{_IMAGE},{_SECOND}"
_MOVED = _SECOND.replace("IMG_B", "SYNTH_MOVED") + "," + _NAME


def _deployment(columns=_ORIGINAL, **options):
    return _table("deployments", columns, **options)


def _failed(**options):
    return _deployment(error=_IMAGE_ERROR, **options)


@pytest.mark.parametrize(
    "columns,pos", [(_ORIGINAL, 3), (_ORIGINAL.replace("IMG_B", "ALIAS"), 3), (_MOVED, 1), (_SECOND, 1)]
)
@pytest.mark.parametrize("pattern", [None, "", "private-match"])
def test_only_a_previous_verified_index_error_can_prompt_manual_review(columns, pos, pattern):
    options = {"label": "app=private-app", "field": "metadata.name=private-name", "pattern": pattern}
    current = _deployment(columns, count=1, **options)
    assert _plan(_prefix([current])) == ()
    assert not dispatch_review.plan(_prefix([current]), static_checks=True).items
    before = _prefix([entry(), _failed(**options)], [entry(), current])
    before[3:5] = reversed(before[3:5])
    (proposal,) = _plan(before)
    assert proposal.summary == {
        "issue": "container_index",
        "retry": True,
        "action": "verify",
        "turn": 2,
        "visible_from": 2,
        "issued": 4,
        "prior_issued": 2,
        "columns": [pos],
        "text_filter": bool(pattern),
    }
    assert proposal.params is None
    for static in (True, False):
        (notice,) = dispatch_review.plan(before, static_checks=static).items
        row = notice.summary
        assert row["category"] == "table_retry" and row["reason"] == "container_index"
        assert row["action"] == "verify" and row["prior"] == [2] and notice.params is None
        note = row["advice"]
        assert f"第 {pos} 列" in note and "第二个容器" in note and "上次" in note
        assert "可能已变化" in note and "删" not in note and "SYNTH" not in note
        assert ("文本筛选" in note) == bool(pattern)
        assert dispatch_draft.prepare(before, static_checks=static).state == "unchanged"


@pytest.mark.parametrize(
    "pending",
    [
        _deployment(namespace="other"),
        _deployment(field=""),
        _deployment(label=""),
        _deployment(pattern=""),
        _deployment(label="app=other"),
        _deployment(field="metadata.name=other"),
        _deployment(pattern="other"),
        _deployment(_IMAGE),
        _deployment(_SECOND.replace("[1]", "[*]")),
        _deployment(_SECOND.replace("image", "name")),
        _deployment(_SECOND.replace("[1]", "[2]")),
        _deployment(_SECOND + "," + _SECOND),
        _table("pods", _ORIGINAL),
    ],
)
def test_scope_and_the_specific_second_image_are_required(pending):
    assert _plan(_prefix([_failed()], [pending])) == ()


@pytest.mark.parametrize(
    "previous",
    [
        [_deployment(count=1)],
        [_deployment()],
        [_deployment(error=_IMAGE_ERROR.replace("length 1", "length 0"))],
        [_deployment(_IMAGE, error=_IMAGE_ERROR)],
        [_failed(header="N")],
        [_deployment(error=_IMAGE_ERROR + " additional")],
        [_failed(), _deployment(count=1)],
        [_deployment(count=1), _failed()],
        [_failed(), _failed()],
    ],
)
def test_latest_same_scope_batch_must_unambiguously_support_the_warning(previous):
    assert _plan(_prefix([_failed()], previous, [_deployment()])) == ()


def test_no_concurrent_or_future_evidence_and_no_double_counting_when_columns_were_dropped():
    assert not _plan(_prefix([_failed(), _failed()]))
    assert not _plan(_prefix([_failed()], [_deployment(), _deployment(_MOVED)]))
    (reduced,) = _plan(_prefix([_failed()], [_deployment(_NAME + "," + _IMAGE)]))
    assert "retry" not in reduced.summary
    unchanged = _prefix([_failed()], [_deployment(count=1)])
    assert unchanged == _prefix([_failed()], [_failed()])
    assert len(_plan(unchanged)) == 1
    damaged = deepcopy(unchanged)
    damaged[3]["content"] = _IMAGE_ERROR
    assert not _plan(damaged)


@pytest.mark.parametrize("sibling", [False, True])
def test_adding_quotes_must_not_mask_known_repeat_risk(sibling):
    pending = [_deployment(_MOVED, label=_LABEL)]
    if sibling:
        pending.append(_deployment(_NAME, label=_LABEL))
    _verify(_check(_prefix([_failed(label=_LABEL)], pending)), "第二个容器", [1])


@pytest.mark.parametrize(
    "response", [_deployment(_MOVED, count=1), _deployment(_MOVED), _deployment(_MOVED, error=_IMAGE_ERROR)]
)
def test_show_current_outcome_separately_from_prior_failure_without_claiming_a_drop(response):
    raw = _raw([_failed()], [response])
    raw["tool_calls"].reverse()
    saved = deepcopy(raw)
    pair, later = _project(raw)["pairs"]
    assert pair["before"] is None and pair["receipt"]["code"] == "columns"
    assert later["before"]["category"] == "table_retry" and later["before"]["prior"] == [2]
    body = json.loads(response["result"]["data"])
    if body["stderr"]:
        assert later["receipt"] == {"code": "columns", "check": None}
    else:
        assert later["receipt"]["facts"] == {
            "kind": "container_retry",
            "columns": [1],
            "count": body["count"],
            "filtered": False,
        }
    result = review_queue.freeze(raw)
    (check,) = result["column_checks"]
    assert check["retry"] and check["prior_call"] == 2 and check["call"] == 1
    text = review_queue.markdown(review_queue.build([{"source": "trace.json", "ticket": "local", **result}]))
    assert "第二个容器" in text and "删掉了" not in text and "private-" not in text
    assert "table_retry" in cli._TOPICS and raw == saved
