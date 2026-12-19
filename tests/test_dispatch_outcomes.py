"""Static risks and actual diagnostics are different variables on the same synthetic request."""

from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_dispatch_comparison import _mixed
from test_endpoint_dispatch import MEMBERS
from test_endpoint_query import BAD_IP, IP, query
from test_query_comparison import COMPILE, SELECTOR
from test_query_visibility import ERRORS, PRIVATE
from test_table_columns import (
    _IMAGE_ERROR,
    _LABEL,
    _LABEL_ERROR,
    _NAME,
    _SERVICES,
    _service,
    _table,
)
from test_table_literals import table
from test_tool_localization_query import _raw

from scripts import dispatch_comparison as comparison
from scripts import dispatch_review as cli
from triage import query_outcome


def _diagnostic(kind="/v1, Resource=pods", label=""):
    return (
        f'Error from server (BadRequest): Unable to find "{kind}" '
        f'that match label selector "{label}", field selector "null": '
        "invalid selector: 'null'; can't understand 'null'"
    )


def _selector(*, error=SELECTOR, **kwargs):
    return table(error=error, field="null", **kwargs)


def _audit(raw):
    pristine = deepcopy(raw)
    report = comparison.audit(raw, static_checks=True)
    assert raw == pristine
    public = json.dumps(report, ensure_ascii=False)
    for marker in (
        "Unable to find",
        "invalid selector",
        PRIVATE,
        "private-",
        ".items",
        ".addresses",
        "invalid array index",
        "Cannot index",
        "SYNTH_1",
        "tool_call_id",
        "tool_call_metadata",
        "PORT_27",
    ):
        assert marker not in public
    return report


def _checked(item):
    report = _audit(_raw([item]))
    (row,) = report["rows"]
    assert row["before"] == "query_static" and not row["preview"]
    return row


@pytest.mark.parametrize(
    "item,reason,code",
    [
        (query(IP, err=BAD_IP), "address_index", "jq_index"),
        (query(MEMBERS, err=BAD_IP), "address_index", "jq_index"),
        (_service(), "service_columns", "columns"),
        (_table("endpointslices", _LABEL + "," + _NAME, error=_LABEL_ERROR), "service_label", "columns"),
        (_selector(error=_diagnostic()), "literal_field_selector", "selector"),
        (
            _selector(
                kind="deployments", label="null", error=_diagnostic("apps/v1, Resource=deployments", "null")
            ),
            "literal_field_selector",
            "selector",
        ),
    ],
)
def test_only_explicit_resource_and_field_diagnostics_confirm_the_warning(item, reason, code):
    row = _checked(item)
    assert row["static_reason"] == reason and row["static_outcome"] == "exact"
    assert row["after"] == code and row["visible_from"] == row["turn"] + 1
    assert row["status"] == "success"


@pytest.mark.parametrize(
    "item,code",
    [
        # The post-reply coach itself declines a non-ip diagnostic even in the same error category.
        (query(IP, err=ERRORS["jq"]), None),
        (_table("services", _SERVICES, error=_IMAGE_ERROR), "columns"),
        (_table("services", _SERVICES, error=_LABEL_ERROR), "columns"),
        (_service(header="SYNTH_1 PORT_27 OTHER9 GROUP29"), "columns"),
        (_selector(), "selector"),
        (_selector(error=_diagnostic(), header="N"), "selector"),
        (_selector(error=_diagnostic("/v1, Resource=services")), "selector"),
        (_selector(error=_diagnostic(), label="null"), "selector"),
        (_selector(error=_diagnostic(label="null")), "selector"),
        (_selector(error=_diagnostic().replace("'null'", "'other'")), "selector"),
        (_selector(error=_diagnostic().replace('field selector "null"', 'field selector ""')), "selector"),
        (_selector(error=_diagnostic() + " extra"), "selector"),
    ],
)
def test_same_tool_and_code_never_suffice_to_prove_the_warning(item, code):
    row = _checked(item)
    assert row["after"] == code and row["static_outcome"] == "category_only"


@pytest.mark.parametrize(
    "item,outcome",
    [
        (query(IP.replace("|", '|select(.metadata.name=="edge-a")|')), "untested_address"),
        (query(IP, err=BAD_IP, version="other/v1"), "unverified"),
        (query(IP, err=COMPILE), "different_error"),
        (_selector(error=_diagnostic() + "\n" + SELECTOR), "unverified"),
        (_table("services", _SERVICES, count=2), "no_diagnostic"),
        (_selector(error=None), "no_diagnostic"),
    ],
)
def test_empty_unknown_and_other_failures_stay_in_the_denominator(item, outcome):
    assert _checked(item)["static_outcome"] == outcome


def test_mixed_decisions_preserve_original_evidence_and_follow_ids_through_reverse_order():
    original = _mixed()
    before = comparison.audit(original)
    data = _audit(original)
    rows = data["rows"]
    assert [(r["issued"], r["call"], r.get("static_outcome")) for r in rows] == [
        (1, 6, "exact"),
        (3, 4, "exact"),
        (4, 3, None),
        (5, 2, None),
        (6, 1, None),
    ]
    for old, new in zip(before["rows"], rows, strict=True):
        assert all(new[key] == value for key, value in old.items() if key != "before")
    original["tool_calls"].reverse()
    assert _audit(original)["rows"] == [{**r, "call": r["issued"]} for r in rows]
    assert _audit(_mixed(successful=True))["rows"][:2] == rows[:2]


@pytest.mark.parametrize("alter", ["id", "alias", "data", "params", "reason"])
def test_receipt_drift_invalidates_the_comparison_even_for_empty_replies(alter):
    raw = _raw([query(IP)])
    request = next(m for m in raw["messages"] if m.get("tool_calls"))["tool_calls"][0]
    reply = next(m for m in raw["messages"] if m["role"] == "tool")
    (client,) = raw["tool_calls"]
    reason = "address_index"
    if alter == "id":
        reply["tool_call_id"] = "private-wrong"
    elif alter == "alias":
        client["result"]["tool_name"] = "private-other"
    elif alter == "data":
        client["result"]["data"] += " "
    elif alter == "params":
        client["result"]["params"]["namespace"] = "outside"
    else:
        reason = "service_label"
    with pytest.raises(ValueError):
        query_outcome.assess(request, reply, client, issued=1, turn=1, reason=reason)
    if alter != "reason":
        with pytest.raises(ValueError):
            comparison.audit(raw, static_checks=True)


def test_cohort_comparison_joins_only_after_freezing_and_verifying_each_query(tmp_path, monkeypatch, capsys):
    inputs = {
        "FL01-r1.json": _mixed(),
        "FL01-r2.json": _raw(
            [query(IP.replace("|", '|select(.metadata.name=="edge-a")|')), _selector(), _service()]
        ),
    }
    digests = {}
    for name, raw in inputs.items():
        content = json.dumps(raw).encode()
        digests[name] = sha256(content).hexdigest()
        (tmp_path / name).write_bytes(content)
    monkeypatch.setattr(comparison.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(comparison.trajectory_cost, "FILES", tuple(inputs))
    calls = []

    def labels(runs, hashes, *, verify_snapshot):
        assert hashes == digests and verify_snapshot is True
        assert len(runs) == len(inputs)
        assert [r["static_outcome"] for r in runs["FL01-r2.json"]["rows"]] == [
            "untested_address",
            "category_only",
            "exact",
        ]
        calls.append(True)
        return {k: {"passed": True} for k in inputs}, {}

    monkeypatch.setattr(comparison.review_queue_audit, "checked_grades", labels)
    args = ["--learn", "--compare-replies", "--static-checks"]
    assert cli.main(args + ["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["version"] == 2 and data["static_checks"] is True
    assert data["static"] == {
        "requests": 5,
        "outcomes": {"exact": 3, "untested_address": 1, "category_only": 1},
        "by_reason": {
            "address_index": {"exact": 1, "untested_address": 1},
            "service_columns": {"exact": 2},
            "literal_field_selector": {"category_only": 1},
        },
    }
    assert cli.main(args) == 0
    rendered = capsys.readouterr().out
    assert "报错明确指向所提示的写法有 3 条" in rendered and "仅错误大类相同有 1 条" in rendered
    inputs["FL01-r2.json"]["tool_calls"][0]["result"]["data"] = "private-changed"
    (tmp_path / "FL01-r2.json").write_text(json.dumps(inputs["FL01-r2.json"]), encoding="utf8")
    with pytest.raises(SystemExit):
        cli.main(args)
    captured = capsys.readouterr()
    assert not captured.out and "private-" not in captured.err and len(calls) == 2
