"""Report only aggregate differences for in-memory omission controls."""

import json
from collections import Counter
from copy import deepcopy

import pytest
from test_service_decision import _NAME, _SIDES, _exchange, _page

from scripts import service_selector_audit as audit
from triage import service_decision as decision


def _messages(side, *, targets=(_NAME,), missing=("label_selector", "field_selector"), issue=None):
    args, data = _page(side, service=targets[0])
    for k in ("label_selector", "field_selector"):
        args[k] = data["scope"][k] = None
    for name in targets[1:]:
        data["results"].extend(_page(side, service=name)[1]["results"])
    data["total_items_processed"] = data["matches_found"] = len(data["results"])
    if issue == "missing":
        del data["scope"][missing[0]]
    elif issue == "non_null":
        data["scope"][missing[0]] = "x"
    elif issue == "empty":
        data["scope"][missing[0]] = ""
    elif issue == "foreign":
        data["scope"]["namespace"] = "other"
    elif issue == "keys":
        del args["namespace"]
    elif issue == "notes":
        data["notes"] = ["warning"]
    elif issue == "total":
        data["total_items_processed"] += 1
    elif issue == "version":
        data["scope"]["api_version"] = "wrong"
    elif issue == "boolean":
        data["scope"][missing[0]] = False
    elif issue == "literal":
        args[missing[0]] = "null"
        missing = missing[1:]
    if issue == "echo":
        req, reply, _ = _exchange(args, data, side)
        req["tool_calls"][0]["function"]["arguments"] = json.dumps(
            {k: v for k, v in args.items() if k not in missing}
        )
        return [req, reply]
    return list(_exchange({k: v for k, v in args.items() if k not in missing}, data, side)[:2])


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize(
    "omit", [("field_selector",), ("label_selector",), ("field_selector", "label_selector")]
)
@pytest.mark.parametrize("names", [(_NAME,), ("cartservice",), (_NAME, "cartservice"), ("cartservice", _NAME)])
def test_broad_reads_use_actual_service_names_instead_of_implied_single_target(side, omit, names):
    standard = _messages(side, targets=names, missing=())
    variant = _messages(side, targets=names, missing=omit)
    for n in range(3):
        reference = decision.preview(standard, _NAME, budget=n)
        plan = decision.preview(variant, _NAME, budget=n)
        assert plan == reference and not plan.summary["already_issued"]
        assert bool(plan.summary["evidence"][side]) == (_NAME in names)
        fresh = decision.preview(variant, _NAME, budget=n, since_turn=2)
        assert not fresh.summary["evidence"][side] and not fresh.summary["already_issued"]


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize(
    "issue",
    [
        "missing",
        "non_null",
        "empty",
        "foreign",
        "keys",
        "notes",
        "total",
        "version",
        "boolean",
        "literal",
        "echo",
    ],
)
def test_a_broader_scope_must_be_explicitly_confirmed_by_the_response(side, issue):
    plan = decision.preview(_messages(side, issue=issue), _NAME, budget=2)
    assert not plan.summary["already_issued"] and not plan.summary["evidence"][side]
    assert plan.summary["selected"] == list(_SIDES)


def _sample():
    requests, replies, archive = [], [], []
    for side in ("service", "slice"):
        args, data = _page(side)
        for k in ("label_selector", "field_selector"):
            args[k] = data["scope"][k] = None
        q, r, c = _exchange(args, data, side)
        _, r, _ = _exchange({k: v for k, v in args.items() if v is not None}, data, side)
        requests.extend(q["tool_calls"])
        replies.append(r)
        archive.append(c)
    final = '{"root_causes":[]}'
    return {
        "messages": [
            {"role": "assistant", "tool_calls": requests},
            *reversed(replies),
            {"role": "assistant", "content": final},
        ],
        "tool_calls": archive,
        "result": final,
        "prompt_version": "v4",
    }


def _cohort(tmp_path, monkeypatch, raw):
    file = audit.trajectory_cost.FILES[0]
    monkeypatch.setattr(audit.trajectory_cost, "FILES", (file,))
    monkeypatch.setattr(audit.trajectory_cost, "DEFAULT", tmp_path)
    (tmp_path / file).write_text(json.dumps(raw), encoding="utf8")


def test_cli_counts_only_and_no_mutation(tmp_path, monkeypatch, capsys):
    raw = _sample()
    original = deepcopy(raw)
    altered = audit._variant(raw["messages"], Counter())
    assert raw == original and altered != raw["messages"]
    assert altered[1:] == raw["messages"][1:]
    _cohort(tmp_path, monkeypatch, raw)
    assert audit.main([]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["counts"] == {"queries": 2, "two_omitted": 2, "investigations": 1, "checkpoints": 1}
    assert all(v["identical"] == 1 and sum(v.values()) == 1 for v in report["budgets"].values())
    assert not captured.err
    assert all(x not in captured.out for x in ("boutique", _NAME, ".metadata", "jq_expr", "192.0.2."))


def test_ambiguous_echo_rejects_whole_comparison_without_leaking_raw_data(tmp_path, monkeypatch, capsys):
    raw = _sample()
    raw["messages"][1]["content"] = "private-response"
    _cohort(tmp_path, monkeypatch, raw)
    with pytest.raises(SystemExit) as exc:
        audit.main([])
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not captured.out and "private-response" not in captured.err


def _receipt_sample():
    raw = _sample()
    for call in raw["tool_calls"]:
        result = call["result"]
        result["params"] = {k: v for k, v in result["params"].items() if v is not None}
    return raw


@pytest.mark.parametrize("reverse", [True, False])
def test_archive_and_visible_messages_keep_the_same_scope_and_coordinates(
    tmp_path, monkeypatch, capsys, reverse
):
    raw = _receipt_sample()
    if reverse:
        raw["tool_calls"].reverse()
    _cohort(tmp_path, monkeypatch, raw)
    assert audit.main(["--archive"]) == 0
    archive = json.loads(capsys.readouterr().out)["archive"]
    assert archive["original"] == archive["variant"]
    assert archive["original"]["groups"] == archive["original"]["endpoint_reply"] == 1
    assert archive["variant"]["service_reply"] == 1
    assert (
        archive["comparison"]["identical_service_reports"]
        == archive["comparison"]["identical_query_reports"]
        == 1
    )
    assert not any(v for key, v in archive["comparison"].items() if key.startswith("changed_"))


def _compact_history(raw):
    raw["messages"] = audit._variant(raw["messages"], Counter())
    return raw


def test_read_only_inspection_does_not_manufacture_draft_arguments():
    raw = _compact_history(_receipt_sample())
    trace = audit.trajectory.review(raw)
    control = deepcopy(raw)
    entries = list(audit.query_review._linked_queries(raw, trace))
    assert len(entries) == 2 and all(not pair and r["category"] == "unknown" for r, pair in entries)
    verified = audit.query_review.assess(raw, trace)
    assert len(verified) == 2 and all(r["category"] == "nonempty" for r in verified)
    assert raw == control


@pytest.mark.parametrize(
    "damage", ["overcomplete", "other", "body", "role", "image", "status", "nested_id", "metadata"]
)
def test_reply_only_facts_cannot_authorize_a_disputed_archive(damage):
    raw = _compact_history(_receipt_sample())
    call = raw["tool_calls"][1]
    result = call["result"]
    if damage == "overcomplete":
        result["params"]["field_selector"] = None
    elif damage == "other":
        result["params"]["namespace"] = "other"
    elif damage == "body":
        result["data"] += " "
    elif damage == "role":
        result["role"] = "assistant"
    elif damage == "image":
        call["images"] = ["x"]
    elif damage == "status":
        call["status"] = "error"
    elif damage == "nested_id":
        result["tool_call_id"] = "wrong"
    else:
        call["arguments"] = {}
    trace = audit.trajectory.review(raw)
    rows = audit.query_review.assess(raw, trace)
    assert all(r["category"] == "unknown" for r in rows if r["call"] == 2)
    assert not audit.service_requirements.inspect(raw)["pages"]
    visible = audit.turn_replay.project(raw, trace)
    assert visible["available"] and visible["events"][1]["endpoint_reply"]


@pytest.mark.parametrize(
    "damage", ["api_version", "extra", "missing", "selector", "namespace", "empty", "echo"]
)
def test_scope_requires_explicit_nulls_and_the_issued_arguments(damage):
    raw = _compact_history(_receipt_sample())
    reply = raw["messages"][1]
    result = raw["tool_calls"][1]["result"]
    body = json.loads(result["data"])
    scope = body["scope"]
    if damage == "missing":
        del scope["label_selector"]
    elif damage == "selector":
        scope["label_selector"] = "kubernetes.io/service-name=frontend"
    elif damage == "empty":
        scope["label_selector"] = ""
    elif damage == "echo":
        reply["content"] = reply["content"].replace("boutique", "other", 1)
    else:
        scope[damage] = "x"
    reply["content"] = reply["content"].removesuffix(result["data"]) + json.dumps(body)
    result["data"] = json.dumps(body)
    trace = audit.trajectory.review(raw)
    event = audit.turn_replay.project(raw, trace)["events"][1]
    assert not {"query_facts", "endpoint_reply", "endpoint_plan", "overlap_reply"}.intersection(event)
    assert not audit.service_requirements.inspect(raw)["pages"]
