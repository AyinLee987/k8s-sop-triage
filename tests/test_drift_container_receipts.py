"""A second-container lookup is valid syntax. Only a uniquely explained receipt is evidence."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_columns import _run
from test_drift_first_verified import _snapshots
from test_drift_verified_prompt import _boundaries
from test_table_columns import _IMAGE_ERROR, _NAME, _SECOND, _service, _table
from test_table_container_retry import _ORIGINAL, _deployment, _failed
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_followup, drift_stream_replay
from triage import decision_drift, drift_prompt


def test_legal_draft_failed_receipt_and_distinct_later_preview():
    raw = _raw([_failed()], [_time()])
    h = raw["messages"]
    report, (draft, seen, last), steps = _snapshots(h)
    assert not draft
    assert (
        seen
        == last
        == [
            {
                "turn": 1,
                "issued": 1,
                "kind": "container_index",
                "verified_from": 2,
                "verified_by": "reply",
                "column": 3,
            }
        ]
    )
    assert decision_drift.first_verified(report) == seen
    assert [a["issued"] for a in decision_drift.earliest(report)] == [2]
    assert not report.get("column_checks")
    assert report["container_checks"] == [{"turn": 1, "issued": 1, "visible_from": 2, "column": 3}]
    broken = deepcopy(report)
    broken["container_checks"][0]["column"] = 4
    with pytest.raises(ValueError):
        cli._check_steps(h, broken)
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, broken)


def test_dropping_the_failed_column_does_not_prove_recovery():
    h = _raw([_failed()], [_deployment(_ORIGINAL.rsplit(",", 1)[0], count=1)])["messages"]
    [row] = drift_followup.inspect(h, verified=True)["rows"]
    assert row["peers"][0]["relation"] == "drop_columns"
    assert row["first_rows"] == [2] and not row["first_narrow"] and "single_page" not in row


def test_default_view_does_not_say_missing_or_repeat_the_identified_error(monkeypatch):
    _, full, row = _run(monkeypatch, [_failed()])
    assert not decision_drift.earliest(row) and not row.get("first_action")
    text = cli.render(full)
    assert "未定位到" not in text and "补证状态未知" not in text
    assert text.count("第二个普通容器") == 1 and "第 3 列" in text


def test_omitted_optional_argument_does_not_undo_verified_receipt_in_the_audit():
    call = _failed()
    del call["result"]["params"]["filter_pattern"]
    h = _raw([call])["messages"]
    [row] = drift_followup.inspect(h, verified=True)["rows"]
    assert row["verified_by"] == "reply" and row["origin"] == "diagnostic"


def test_reply_is_available_before_next_choice_and_changes_only_optional_input():
    raw = _raw([_failed()], [_deployment()])
    h = raw["messages"]
    actor, rows, extra = next(_boundaries(h))
    assert not actor.first_verified and extra
    [seen] = actor.first_verified_after_replies(rows, compacted=False)["first_verified"]
    assert seen["kind"] == "container_index" and seen["verified_by"] == "reply"
    assert "第 3 列" in seen["note"] and "第二个" in seen["note"] and "端口" not in seen["note"]
    assert "第 3 列" in extra[-1]["content"] and extra[-1] != rows[-1]
    assert not drift_prompt.verified_batch(h[:-1], compacted=False)["actions"]
    assert "第 3 列" in cli._render_verified(
        cli._compact_verified(
            {
                "records": [{"run": "demo", **decision_drift.locate(h, compacted=False)}],
                "runs": 1,
                "checked_prefixes": True,
            }
        ),
        {"records": [decision_drift.locate(h, compacted=False)]},
    )


def test_ties_follow_issue_order_and_keep_both_sources_in_the_archive_report():
    raw = _raw([_failed(), _service()])
    raw["tool_calls"].reverse()
    h = raw["messages"]
    for _ in range(2):
        _, (before, after), _ = _snapshots(h)
        assert [a["issued"] for a in before] == [2]
        assert [a["issued"] for a in after] == [1, 2]
        assert [a["verified_by"] for a in after] == ["reply", "draft"]
        audit = drift_followup.audit(h, raw["tool_calls"], verified=True)
        assert [(r["issued"], r["archive"]) for r in audit["rows"]] == [(1, 2), (2, 1)]
        h[3:5] = reversed(h[3:5])


@pytest.mark.parametrize(
    "variant",
    [
        "ok",
        "first",
        "ambiguous",
        "duplicate",
        "alias",
        "other_kind",
        "different_error",
        "header",
        "rows",
        "echo",
        "name",
        "status",
    ],
)
def test_no_link_without_exact_diagnostic_and_one_possible_index(variant):
    cols = f"{_NAME},{_SECOND}"
    kind = "deployments"
    if variant == "first":
        cols = cols.replace("[1]", "[0]")
    elif variant == "ambiguous":
        cols += ",PORT:.spec.ports[1].port"
    elif variant == "duplicate":
        cols += "," + _SECOND.replace("IMG_B", "ANOTHER")
    elif variant == "alias":
        cols += "," + _NAME
    elif variant == "other_kind":
        kind = "replicasets"
    call = _table(kind, cols, error=_IMAGE_ERROR)
    if variant == "ok":
        call = _deployment(count=1)
    if variant in ("different_error", "header", "rows"):
        data = json.loads(call["result"]["data"])
        if variant == "different_error":
            data["stderr"] = _IMAGE_ERROR.replace("length 1", "length 0")
        elif variant == "header":
            data["header"] = "NAME"
        else:
            data.update(rows=["one"], count=1)
        call["result"]["data"] = json.dumps(data)
    h = _raw([call])["messages"]
    if variant == "echo":
        h[3]["content"] = h[3]["content"].replace("deployments", "elsewhere", 1)
    elif variant == "name":
        h[3]["name"] = "other"
    elif variant == "status":
        h[3]["status"] = "no_data"
    r = decision_drift.locate(h, compacted=False)
    if variant == "name":
        assert r is None
    else:
        assert r and not r.get("container_checks") and not decision_drift.first_verified(r)
