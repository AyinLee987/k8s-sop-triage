"""A public self-report is a claim. Only original calls and receipts supply evidence."""

import json
from copy import deepcopy

import pytest
from test_drift_first_verified import _example
from test_drift_verified_prompt import _boundaries
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from triage import drift_self_review as check


def _trial():
    return next(_boundaries(_example()["messages"]))


def _sent(rows):
    return [*deepcopy(rows), check.question()]


def _answer(*pairs):
    return json.dumps({"issues": [{"position": n, "kind": code} for n, code in pairs]})


def _begin(actor, rows, sent):
    return actor.begin_self_review(rows, compacted=False, sent=sent)


def test_reverse_arrival_and_tied_issues_are_bound_to_issue_order():
    actor, rows, noted = _trial()
    before = deepcopy((rows, noted, actor.first_verified))
    reports = []
    for source, label in ((rows, "question_only"), (noted, "annotated"), (None, "unknown")):
        sent = _sent(source) if source else None
        finish = _begin(actor, rows, sent)
        if sent:
            sent.clear()
        report = finish(_answer((2, "metadata_path"), (1, "address_index")))
        assert finish(_answer()) is None
        assert report.pop("input") == label and report["through_turn"] == 1
        assert report["state"] == "checked" and report["matched"] == [
            {"issued": 1, "kind": "address_index", "verified_by": "reply"},
            {"issued": 2, "kind": "metadata_path", "verified_by": "draft"},
        ]
        assert not report["position_only"] and not report["unverified"] and not report["missed"]
        assert all(
            s not in json.dumps(report) for s in ("request-", "private", "edge-", "boutique", "stderr")
        )
        reports.append(report)
    assert reports[0] == reports[1] == reports[2]
    assert before == (rows, noted, actor.first_verified)
    assert _begin(actor, noted, _sent(noted)) is None


@pytest.mark.parametrize("kind", ["invalid_field_selector", "metadata_path", "invalid_column_path"])
def test_one_issued_call_can_have_more_than_one_substantiated_reason(kind):
    from test_table_literals import table

    request = table(field="metadata.name", expr=".metadata.labels.app.kubernetes.io/name")
    actor, rows, _ = next(_boundaries(_raw([request])["messages"]))
    item = _begin(actor, rows, _sent(rows))(_answer((1, kind)))
    if kind == "invalid_column_path":
        assert not item["matched"] and len(item["position_only"]) == 1
    else:
        assert item["matched"] == [{"issued": 1, "kind": kind, "verified_by": "draft"}]
        assert not item["position_only"] and not item["missed"]


def test_repeated_bad_address_includes_the_same_local_field_error():
    steps = _boundaries(_raw([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])["messages"])
    actor, rows, _ = next(steps)
    claim = _answer((1, "repeated_address_access"))
    assert _begin(actor, rows, None)(claim)["position_only"]
    actor, rows, _ = next(steps)
    for kind in ("address_index", "repeated_address_access"):
        result = _begin(actor, rows, None)(_answer((1, kind)))
        assert result["matched"] == [{"issued": 2, "kind": kind, "verified_by": "draft"}]


def test_same_position_wrong_kind_and_omission_are_distinct():
    actor, rows, _ = _trial()
    item = _begin(actor, rows, _sent(rows))(_answer((1, "metadata_path")))
    assert item["position_only"] == [
        {"issued": 1, "kind": "address_index", "reported": "metadata_path", "verified_by": "reply"}
    ]
    assert not item["matched"] and not item["unverified"]
    assert [v["issued"] for v in item["missed"]] == [2]
    empty = _begin(actor, rows, None)(_answer())
    assert [v["issued"] for v in empty["missed"]] == [1, 2]


def test_numbering_starts_at_one_each_turn_and_unverified_does_not_mean_false():
    turns = _boundaries(_raw([query(IP, err=BAD_IP)], [query(ADDRESS)])["messages"])
    actor, rows, _ = next(turns)
    first = _begin(actor, rows, None)
    actor, later, _ = next(turns)
    assert _begin(actor, rows, None) is None
    second = _begin(actor, later, _sent(later))(_answer((1, "other")))
    assert second["through_turn"] == 2 and second["unverified"] == [{"issued": 2, "reported": "other"}]
    assert not second["matched"] and not second["missed"]
    assert first(_answer((1, "address_index")))["matched"][0]["issued"] == 1


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        b'{"issues":[]}',
        "null",
        '{"issues":[],"issues":[]}',
        '{"issues":[{"position":1,"position":1,"kind":"metadata_path"}]}',
        '{"issues":[],"other":"sensitive"}',
        _answer((True, "metadata_path")),
        _answer((1.0, "metadata_path")),
        _answer((0, "other")),
        _answer((3, "other")),
        _answer((1, "other"), (1, "address_index")),
        _answer((1, "private")),
    ],
)
def test_only_one_strict_public_answer_can_be_recorded(raw):
    actor, rows, _ = _trial()
    finish = _begin(actor, rows, None)
    assert finish(raw) == {
        "through_turn": 1,
        "input": "unknown",
        "state": "absent" if raw is None else "invalid",
    }
    assert finish(_answer()) is None


def _citation(actor, rows, *refs):
    sent = [*deepcopy(rows), check.question(with_receipts=True)]
    first = actor.begin_self_review(rows, compacted=False, sent=sent, with_receipts=True)
    assert _begin(actor, rows, sent) is None
    issues = [
        {"position": i, "kind": kind, "receipt": ref}
        for i, (kind, ref) in enumerate(zip(("address_index", "metadata_path"), refs, strict=True), 1)
    ]
    return first(json.dumps({"issues": issues}))


def test_call_and_receipt_ordinals_are_separate_even_with_ties():
    actor, rows, _ = _trial()
    correct = _citation(actor, rows, 2, 1)
    swapped = _citation(actor, rows, 1, 2)
    duplicate = _citation(actor, rows, 2, 2)
    unknown = _citation(actor, rows, None, None)
    assert correct["matched"] == swapped["matched"] == duplicate["matched"] == unknown["matched"]
    assert correct["paired_matches"] == [1, 2] and duplicate["paired_matches"] == [1]
    assert not swapped["paired_matches"] and not unknown["paired_matches"]
    assert swapped["citations"] == [
        {"issued": 1, "receipt": 1, "expected_receipt": 2},
        {"issued": 2, "receipt": 2, "expected_receipt": 1},
    ]
    assert all(c["receipt"] is None for c in unknown["citations"])
    assert not _begin(actor, rows, None)(_answer()).get("with_receipts")
    assert actor.begin_self_review(rows, compacted=False, sent=_sent(rows), with_receipts=True) is None
    assert actor.begin_self_review(rows, compacted=False, sent=None, with_receipts=1) is None
    finish = actor.begin_self_review(rows, compacted=False, sent=None, with_receipts=True)
    assert finish(_answer((1, "address_index")))["state"] == "invalid"


@pytest.mark.parametrize("value", [True, 0, 3, 2.0, "2", []])
def test_invalid_receipt_position_is_not_a_missing_reference(value):
    actor, rows, _ = _trial()
    assert _citation(actor, rows, value, 1)["state"] == "invalid"


def test_altered_calls_and_prompts_are_not_treated_as_unannotated():
    actor, rows, noted = _trial()
    invalid = [[], rows, _sent(rows[:-1]), _sent([*rows[:-2], *reversed(rows[-2:])])]
    for i in (0, -1, -2):
        sent = _sent(rows)
        sent[i]["content"] += "extra"
        invalid.append(sent)
    sent = _sent(noted)
    sent[-2]["content"] = "changed" + sent[-2]["content"]
    invalid.append(sent)
    for trial in invalid:
        assert _begin(actor, rows, trial) is None
    assert actor.begin_self_review(rows, compacted=True, sent=_sent(rows)) is None
    assert _begin(actor, rows[:-1], None) is None
    assert _begin(actor, rows, _sent(rows)) is not None
