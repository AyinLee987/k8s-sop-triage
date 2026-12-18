"""Use only pending arguments to warn. Require separately bound evidence to count failures."""

import json
from copy import deepcopy

import pytest
from test_dispatch_review_cli import _json
from test_log_arguments import FIXED, broken
from test_log_filter_guard import CONFLICT
from test_table_dispatch import _prefix
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import dispatch_comparison
from triage import dispatch_draft, dispatch_review

_BAD = {**FIXED, "end_time": "null", "exclude_filter": "null"}
_ERROR = "Error fetching logs: Unknown string format: null"


@pytest.mark.parametrize(
    "include,exclude,phrase",
    [
        ("null", None, "只保留含 null 的行"),
        ("null", "private", "只保留含 null 的行"),
        (None, "null", "包括 NullPointerException"),
        ("null", "null", "命中的行都会被排除"),
        ("null|timeout", None, None),
        (None, " null", None),
        (None, None, None),
    ],
)
def test_secondary_filter_risk_never_authorizes_a_second_edit(include, exclude, phrase):
    params = {**_BAD, "start_time": "-60", "filter": include, "exclude_filter": exclude}
    messages = _prefix([result(params=params)])
    before = deepcopy(messages)
    assert not dispatch_review.plan(messages).items
    (item,) = dispatch_review.plan(messages, static_checks=True).items
    hint = item.summary
    assert hint["reason"] == "literal_end_time" and hint["action"] == "verify"
    assert item.params is None and hint["field"] == "end_time"
    assert "private" not in hint["advice"]
    assert ("另行核对筛选意图" in hint["advice"]) == bool(phrase)
    if phrase:
        assert phrase in hint["advice"] and "不区分大小写" in hint["advice"]
        draft = dispatch_draft.preview_open_log_end(messages, position=1)
        assert draft == dispatch_draft.Draft("held")
    assert messages == before


def test_warn_for_decoded_string_only_without_preview_or_private_values():
    batch = [
        result(params={**_BAD, "end_time": None}),
        result(params=_BAD),
        result(params=_BAD, name="private-other"),
        result(params={**_BAD, "end_time": ""}),
        result(params={**_BAD, "end_time": " null "}),
        result(params={**_BAD, "end_time": "NULL"}),
        result(params={**FIXED, "filter": "null"}),
        result(params={"start_time": "null"}),
        result(params={"nested": _BAD}),
    ]
    prefix = _prefix(batch)
    fn = prefix[-1]["tool_calls"][1]["function"]
    fn["arguments"] = fn["arguments"].replace('"null"', r'"nu\u006cl"')
    before = deepcopy(prefix)
    assert not dispatch_review.plan(prefix).items
    review = dispatch_review.plan(prefix, static_checks=True)
    assert review.state == "ready"
    note, start = review.items
    assert start.summary["reason"] == "literal_start_time" and start.summary["position"] == 8
    row = note.summary
    assert row["position"] == row["issued"] == 2 and not row["prior"]
    assert row["category"] == "log_time" and row["reason"] == "literal_end_time"
    assert (
        row["action"] == "verify" and row["field"] == "end_time" and note.params is None
    )
    assert "JSON null" in row["advice"] and "限定窗口" in row["advice"]
    public = json.dumps(review.summary(), ensure_ascii=False)
    assert SECRET not in public and FIXED["pod_name"] not in public
    assert dispatch_draft.prepare(prefix, static_checks=True) == dispatch_draft.Draft(
        "unchanged"
    )
    assert before == prefix


@pytest.mark.parametrize(
    "args",
    [
        '{"end_time":null,"end_time":"null"}',
        '{"end_time":"null","extra":NaN}',
        '[{"end_time":"null"}]',
        '{"end_time":"null"',
    ],
)
def test_do_not_guess_from_fragments_or_ambiguous_arguments(args):
    prefix = _prefix([result(params=FIXED)])
    prefix[-1]["tool_calls"][0]["function"]["arguments"] = args
    assert all(
        n.summary["category"] != "log_time"
        for n in dispatch_review.plan(prefix, static_checks=True).items
    )


def test_predecoded_object_is_still_rejected_by_the_transport_contract():
    prefix = _prefix([result(params=_BAD)])
    prefix[-1]["tool_calls"][0]["function"]["arguments"] = _BAD
    assert dispatch_review.plan(prefix, static_checks=True).state == "invalid"


def test_sibling_filter_warning_is_preserved_and_scoped_to_the_valid_window():
    prefix = _prefix(
        [result(params=CONFLICT), result(params={**CONFLICT, "end_time": "null"})]
    )
    (previous,) = dispatch_review.plan(prefix).items
    first, note = dispatch_review.plan(prefix, static_checks=True).items
    assert previous.summary["category"] == "log_filter"
    assert first == previous and note.summary["position"] == 2
    assert "end_time" in note.summary["advice"] and note.params is None


def test_broken_filter_and_invalid_time_do_not_admit_a_single_field_repair():
    prefix = _prefix([result(params=_BAD)])
    prefix[-1]["tool_calls"][0]["function"]["arguments"] = broken(_BAD)
    review = dispatch_review.plan(prefix, static_checks=True)
    assert review.state == "ready" and not dispatch_review.plan(prefix).items
    (warning,) = review.items
    assert warning.summary["reason"] == "invalid_json" and warning.params is None
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"


def _failure(params=_BAD):
    raw = _raw(
        [
            result(params=params, status="error", body=_ERROR + ":\n\n"),
            result(params=FIXED),
        ]
    )
    raw["tool_calls"][0]["result"].update(error=_ERROR, data=None)
    raw["tool_calls"].reverse()
    return raw


@pytest.mark.parametrize("end", [None, FIXED["end_time"], "null"])
def test_unknown_start_is_not_repaired_by_clearing_the_end(end):
    raw = _failure({**FIXED, "start_time": "null", "end_time": end})
    messages = raw["messages"][:-3]
    before = deepcopy(raw)
    (notice,) = dispatch_review.plan(messages, static_checks=True).items
    row = notice.summary
    assert row["action"] == "verify" and notice.params is None and not row["prior"]
    assert "JSON null" not in row["advice"]
    if end == "null":
        assert row["reason"] == "literal_time_bounds" and "field" not in row
        assert row["fields"] == ["start_time", "end_time"]
    else:
        assert row["reason"] == "literal_start_time" and row["field"] == "start_time"
    assert dispatch_draft.prepare(messages, static_checks=True).state == "unchanged"
    assert dispatch_draft.preview_open_log_end(messages, position=1).state == "unchanged"
    (checked,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
    assert checked["before"] == "log_time" and checked["status"] == "error"
    assert raw == before


@pytest.mark.parametrize("start", [None, "", " NULL ", "null ", "NULL", -30, "null|error"])
def test_other_start_shapes_do_not_trigger_a_literal_time_warning(start):
    prefix = _prefix([result(params={**FIXED, "start_time": start, "filter": "null"})])
    review = dispatch_review.plan(prefix, static_checks=True)
    assert review.state == "ready" and not review.items


def test_siblings_are_matched_by_id_and_future_replies_do_not_change_the_advice(
    tmp_path,
):
    raw = _failure()
    before = deepcopy(raw)
    (row,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
    assert row["issued"] == 1 and row["call"] == 2 and row["before"] == "log_time"
    assert row["after"] is None and row["status"] == "error" and not row["preview"]
    assert raw == before
    messages = raw["messages"]
    issued = _json(tmp_path, messages[:-3], "--turn", "1", "--static-checks")
    messages[-2]["content"] = "private future"
    assert issued["categories"] == {"log_time": 1}
    assert _json(tmp_path, messages, "--turn", "1", "--static-checks") == issued


@pytest.mark.parametrize(
    "part", ["status", "data", "params", "echo", "body", "error", "other_channel"]
)
def test_contradictory_receipts_are_never_counted(part):
    raw = _failure()
    saved = raw["tool_calls"][1]["result"]
    reply = raw["messages"][-2]
    if part == "status":
        reply["status"] = "success"
    elif part == "data":
        saved["data"] = SECRET
    elif part == "params":
        saved["params"]["end_time"] = None
    elif part == "echo":
        reply["content"] = reply["content"].replace(
            '"end_time": "null"', '"end_time": null'
        )
    elif part == "body":
        reply["content"] += SECRET
    elif part == "error":
        saved["error"] = "another error"
    else:
        raw["tool_calls"][1]["content"] = SECRET
    with pytest.raises(ValueError):
        dispatch_comparison.audit(raw, static_checks=True)
