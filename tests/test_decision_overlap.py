"""A monitor note after a batch cannot be counted before changing that same batch."""

from copy import deepcopy
from itertools import product

import pytest
from test_decision_log_repeat import _broken
from test_diagnosis_draft import answer, broken
from test_log_claim import _page
from test_log_recheck import _row
from test_monitor_log_scope import _case

from scripts import decision_overlap as audit
from triage import grading_feedback


def _counts(rows):
    messages = [*rows, {"role": "assistant", "content": answer(broken())}]
    raw = {"messages": messages, "result": messages[-1]["content"]}
    saved = deepcopy(raw)
    counts = audit._read(raw)
    assert raw == saved and all(type(x) is int for x in counts.values())
    return counts


@pytest.mark.parametrize("reverse", [True, False])
def test_monitor_retraction_and_later_answer_are_distinct(reverse):
    rows = _case([_page()], [_page(200)], reverse=reverse)
    counts = _counts(rows)
    assert counts["first_only_scope"] == counts["scope_and_answer"] == 1
    assert counts["eligible_answer"] == counts["eligible_scope"] == 1
    assert not counts["eligible_scope_active"] and not counts["final_scope"]
    assert counts["first_only_answer"] == 0 and not counts["scope_only"]


@pytest.mark.parametrize("reverse", [True, False])
def test_no_temporary_notice_between_replies_in_one_batch(reverse):
    counts = _counts(_case([_page(), _page(200)], reverse=reverse))
    assert counts["scope"] == 0 and counts["first_only_answer"] == 1


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("batch,position", [(1, 1), (1, 2), (2, 1)])
def test_tool_location_is_issued_order_even_if_results_are_reversed(batch, position, reverse):
    rows = _case([_row(limit=2), _row(limit=3)], [_row()], reverse=reverse)
    message = rows[1 if batch == 1 else 4]
    req = message["tool_calls"][position - 1]
    req["function"] = _broken({"tool_calls": [req]})["tool_calls"][0]["function"]
    saved = deepcopy(rows)
    assert audit._log_turn(rows) == batch
    assert rows == saved


def test_first_notification_and_censoring_for_every_order_through_four_batches():
    for n in range(1, 5):
        locations = [None, *range(1, n + 1)]
        for timeline, field, log, final in product(
            product([False, True], repeat=n), locations, locations, [False, True]
        ):
            if field and log == field:
                continue
            expected = []
            current = False
            stopped = False
            kept = 0
            for i, active in enumerate(timeline, 1):
                if i in (field, log):
                    expected.append("field" if i == field else "log")
                    stopped = True
                if active:
                    expected.append("scope")
                if not stopped:
                    current = active
                    kept += active
            if final:
                expected.append("answer")
            counts = audit._summarize(timeline, field, log, final)
            selected = [key for key in ("scope", "field", "log", "answer") if counts["first_only_" + key]]
            assert selected == expected[:1]
            assert counts["any"] == bool(expected)
            assert counts["eligible_snapshots"] == kept and counts["eligible_scope_active"] == current
            assert counts["eligible_answer"] == (final and not stopped)
            assert counts["eligible_scope"] == bool(kept)


@pytest.mark.parametrize("field,log", [(0, None), (1, 1), (True, None), (None, False), (2, None)])
def test_invalid_decision_order_cannot_be_interpreted_as_silence(field, log):
    with pytest.raises(ValueError):
        audit._summarize([None], field, log, False)


@pytest.mark.parametrize("bad", ["missing", "question", "compaction", "partial", "grade"])
def test_unsupported_source_or_incomplete_receipt_must_abort_the_study(bad):
    data = _case([_page()])
    data.append({"role": "assistant", "content": "ready"})
    raw = {"messages": data, "result": "ready"}
    if bad == "missing":
        data[0]["content"] = "unverified"
    elif bad == "question":
        data.insert(-1, {"role": "user", "content": "new question"})
    elif bad == "compaction":
        raw["num_compactions"] = 1
    elif bad == "partial":
        del data[-2]
    else:
        raw[next(iter(grading_feedback.FIELDS))] = None
    with pytest.raises(ValueError):
        audit._read(raw)
