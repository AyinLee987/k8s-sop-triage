"""A confirmed projection change is a gap to review, never a new verified failure."""

import json
from copy import deepcopy

import pytest
from test_drift_columns import _run
from test_drift_stream_replay import _OFFLINE, _steps
from test_drift_verified_prompt import _boundaries
from test_query_comparison import entry
from test_table_columns import _CASES, _IMAGE_ERROR, _NAME, _REPAIRED, _SECOND, _table
from test_table_dispatch import _prefix, _reduced, _service
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_stream_replay as replay
from triage import decision_drift
from triage.decision_drift_observer import _needs_verification

_LOSS = {
    "turn": 2,
    "issued": 2,
    "prior_issued": 1,
    "prior_visible_from": 2,
    "issue": "service_columns",
    "columns": [2, 4],
    "text_filter": False,
}


@pytest.mark.parametrize("kind,projection,error,issue,positions,repair,reduced", _CASES)
@pytest.mark.parametrize("filtered", [True, False])
def test_show_which_original_columns_without_disclosing_arguments(
    monkeypatch, kind, projection, error, issue, positions, repair, reduced, filtered
):
    options = {"pattern": "private-text" if filtered else None}
    previous = _table(kind, projection, error=error, **options)
    current = _table(kind, reduced, count=1, **options)
    h, full, row = _run(monkeypatch, [previous], [current])
    expected = dict(_LOSS, issue=issue, columns=positions, text_filter=filtered)
    assert row["column_losses"] == [expected]
    assert "column_losses" not in decision_drift.pending(h[:3], compacted=False)
    partial = decision_drift.pending(h[:5], compacted=False)
    assert partial["column_losses"] == row["column_losses"]
    # The earlier array bounds receipt can be verified. Dropping the
    # column in the later request remains only a gap, never a second error.
    verified = decision_drift.verified_actions(partial)
    assert [(v["issued"], v["kind"]) for v in verified] == (
        [(1, "container_index")] if issue == "container_index" else []
    )
    assert row["gaps"] == [{"issued": 2, "turn": 2, "kind": "check_fields", "prior": [1]}]
    text = cli.render(full)
    assert ("删列可能改变匹配的对象" in text) == filtered
    assert {
        "service_columns": "第 2 列（Service 端口号）、第 4 列（选择器的 app 值）",
        "container_index": f"第 {positions[0]} 列（第二个普通容器的镜像）",
        "service_label": "第 1 列（切片的服务标签）",
    }[issue] in text
    for token in (
        "private-",
        "SYNTH_1",
        "BIND_9",
        "PORT_27",
        "GROUP29",
        "IMG_B",
        ".metadata.name",
        "tool_call_id",
    ):
        assert token not in text + json.dumps(row)


def test_delayed_drop_belongs_to_the_later_decision_not_the_previous_receipt():
    h = _prefix([entry(), _service(), entry()], [entry()], [entry(), _reduced()])
    h[3:6] = reversed(h[3:6])
    step = decision_drift.pending(h, compacted=False)
    assert step["column_losses"] == [dict(_LOSS, turn=3, prior_issued=2, issued=6)]
    assert not _needs_verification(step)
    assert "column_losses" not in decision_drift.locate(h[:-2], compacted=False)
    report = decision_drift.locate(h, compacted=False)
    cli._check_steps(h, report)
    report["column_losses"][0]["prior_issued"] = 3
    with pytest.raises(ValueError):
        cli._check_steps(h, report)


def test_two_different_objects_in_one_batch_use_their_own_columns():
    kind, columns, error, issue, positions, _, reduced = _CASES[1]
    h = _prefix([_service(), _table(kind, columns, error=error)], [_table(kind, reduced), _reduced()])
    step = decision_drift.pending(h, compacted=False)
    by_call = {row["issued"]: row for row in step["column_losses"]}
    assert by_call == {
        3: dict(_LOSS, issue=issue, columns=positions, prior_issued=2, issued=3),
        4: dict(_LOSS, issued=4),
    }


@pytest.mark.parametrize(
    "h",
    [
        _prefix([_service()], [_table("services", _REPAIRED)]),
        _prefix([_service()], [_reduced(pattern="private")]),
        _prefix([_service(), _service()], [_reduced()]),
        _prefix([_service()], [_reduced(), _reduced()]),
        _prefix([_service()], [_table("services", _NAME, count=1)], [_reduced()]),
        _prefix(
            [_table("deployments", f"{_NAME},{_SECOND}", error=_IMAGE_ERROR)],
            [_table("deployments", f"{_SECOND},{_NAME}")],
        ),
    ],
)
def test_retries_repairs_changed_scopes_and_competing_queries_are_not_exact_drops(h):
    step = decision_drift.pending(h, compacted=False)
    assert step is not None and "column_losses" not in step


def test_observer_displays_loss_without_new_feedback_or_changing_the_first_action():
    h = _raw([_service()], [_reduced(count=1)])["messages"]
    batches = _boundaries(h)
    actor, _, first_input = next(batches)
    original = actor.first_verified
    assert first_input and original[0]["issued"] == 1
    actor, _, second_input = next(batches)
    assert actor.current["column_losses"] == [_LOSS]
    assert actor.first_verified == original and second_input is None
    actor.current["column_losses"][0]["columns"].clear()
    assert actor.first_verified == original


@pytest.mark.parametrize("bad", [0, 4, True, 2.0, "2"])
def test_skip_no_out_of_timeline_loss_or_mutated_columns(bad):
    steps = _steps()
    steps[1][0]["column_losses"] = [deepcopy(_LOSS)]
    expected = {**_OFFLINE, "column_losses": [dict(_LOSS, turn=bad)]}
    with pytest.raises(ValueError):
        replay.check(steps, expected)
    expected["column_losses"] = [dict(_LOSS, columns=[2, 3])]
    with pytest.raises(ValueError):
        replay.check(steps, expected)
