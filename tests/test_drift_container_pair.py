"""Paired name and image columns share the same index. No dispatch or saved histories."""

import json
from copy import deepcopy

import pytest
from test_drift_verified_prompt import _boundaries
from test_table_columns import _IMAGE_ERROR, _table
from test_table_container_evidence import _query
from test_tool_localization_query import _raw

from experiments.tableprinter import deployment_inventory as fixture
from scripts import decision_drift as cli
from scripts import drift_prefix_containers
from triage import decision_drift, drift_prompt, table_columns


def _failed(columns, *, error=_IMAGE_ERROR):
    return _table("deployments", columns, error=error)


@pytest.mark.parametrize("key,field", [("image_first", "镜像"), ("name_first", "名称")])
@pytest.mark.parametrize("arrival", [1, 2])
def test_only_first_evaluated_field_is_reported_and_only_after_bound_failure(key, field, arrival):
    failed = _failed(fixture.COLUMNS[key])
    ordinary = _table("deployments", fixture.COLUMNS["list"], count=1)
    h = _raw([ordinary, failed])["messages"]
    replies = {m["tool_call_id"]: m for m in h[3:5]}
    h[3:5] = [replies[c["id"]] for c in h[2]["tool_calls"]]
    if arrival == 1:
        h[3:5] = reversed(h[3:5])
    before = deepcopy(h)
    assert not drift_prompt.verified_step(h[:3], phase="tools", compacted=False)["phase_actions"]
    [action] = drift_prompt.verified_step(h[:-1], phase="replies", compacted=False)["phase_actions"]
    assert action["issued"] == 2 and action["kind"] == "container_index"
    assert f"第 5 列读取第二个普通容器的{field}时越界" in action["note"]
    assert "第 6 列" not in action["note"]
    actor, rows, note = next(_boundaries(h))
    assert note[2 + arrival]["content"].endswith(action["note"]) and note[5 - arrival] == rows[5 - arrival]
    report = actor.first_verified_after_replies(rows, compacted=False)
    assert report["first_verified"] == [{"turn": 1, **action}]
    claim = json.dumps({"issues": [{"position": 2, "receipt": arrival, "kind": "container_index"}]})
    assert actor.begin_self_review(rows, compacted=False, sent=None, with_receipts=True)(claim)[
        "paired_matches"
    ] == [2]
    full = decision_drift.locate(h, compacted=False)
    [check] = full["container_checks"]
    assert check.get("field", "image") == ("name" if key == "name_first" else "image")
    cli._check_steps(h, full)
    assert table_columns._columns(failed["result"]["params"]) is None
    assert h == before


def test_name_first_has_matching_rendered_output_and_rejects_corrupted_archive_field():
    from test_drift_first_verified import _snapshots

    from scripts import drift_stream_replay

    h = _raw([_failed(fixture.COLUMNS["name_first"])])["messages"]
    record, (_, found), steps = _snapshots(h)
    assert found[0]["field"] == "name" and found[0]["column"] == 5
    compact = cli._compact_verified(
        {"records": [{"run": "demo", **record}], "runs": 1, "checked_prefixes": True}
    )
    text = cli._render_verified(compact, {"records": [record]})
    assert "第 5 列读取第二个普通容器的名称" in text
    assert "第 5 列读取第二个普通容器的镜像" not in text
    broken = deepcopy(record)
    broken["container_checks"][0]["field"] = "image"
    with pytest.raises(ValueError):
        cli._check_steps(h, broken)
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, broken)


def test_new_evidence_metadata_must_match_before_attaching_any_later_page():
    h = _raw([_failed(fixture.COLUMNS["name_first"])], [_query()])["messages"]
    checks = decision_drift.locate(h, compacted=False)["container_checks"]
    [entry] = checks
    assert entry["column"] == 5 and entry["field"] == "name"
    [page] = drift_prefix_containers.trace(h, checks)
    assert page["issued"] == 2 and page["prior_issued"] == 1
    assert not drift_prefix_containers.trace(h, [{**entry, "field": "image"}])
    assert not drift_prefix_containers.trace(h, [{k: v for k, v in entry.items() if k != "field"}])


@pytest.mark.parametrize(
    "extra",
    [
        ",PORT:.spec.ports[1].port",
        ",INIT:.spec.template.spec.initContainers[1].name",
        ",REPEAT:.spec.template.spec.containers[1].name",
        ",OTHER:.spec.template.spec.containers[1].image",
        ",X:.spec.template.spec.containers[2].image",
        ",PROXY:.metadata.namespace",
        ",IDX:.spec.other[0].key",
    ],
)
def test_ambiguous_or_repeated_columns_get_no_new_finding(extra):
    rows = _raw([_failed(fixture.COLUMNS["name_first"] + extra)])["messages"]
    assert not drift_prompt.verified_batch(rows[:-1], compacted=False)["actions"]


@pytest.mark.parametrize(
    "error", [_IMAGE_ERROR.replace("length 1", "length 0"), _IMAGE_ERROR + " incomplete", None]
)
def test_similar_errors_and_success_do_not_count(error):
    rows = _raw([_failed(fixture.COLUMNS["name_first"], error=error)])["messages"]
    assert not drift_prompt.verified_batch(rows[:-1], compacted=False)["actions"]
