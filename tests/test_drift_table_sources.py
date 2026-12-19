"""Bind a change in column source to its original action, without assuming caller intent."""

import json
from argparse import Namespace
from copy import deepcopy
from pathlib import Path

import pytest
from service_source_pairs import _DATA, _NAMES, _call, cases
from test_drift_example import _demo
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_table_sources as observe


def _changes(h):
    report = cli.decision_drift.locate(h, compacted=False)
    assert report
    return observe.changes(h, report)


def _item(n):
    return {
        "issued": n + 3,
        "turn": 2,
        "prior_issued": n + 1,
        "prior_turn": 1,
        "column": 4,
        "kind": "selector_to_service_label",
    }


def test_each_of_the_32_cases_is_correct_as_a_set_before_replies():
    for h, status, missing, truth in cases():
        before = deepcopy(h)
        assert _changes(h[:3]) == []
        expected = [_item(n) for n in missing]
        assert _changes(h[:6]) == expected
        assert _changes(h) == expected
        if status == "one":
            assert len(expected) == 1
        assert before == h
        h[3:5] = reversed(h[3:5])
        assert _changes(h) == expected


def _example(kind="label", name=_NAMES[0]):
    return _call(_DATA["cases"][0], name, kind)


@pytest.mark.parametrize(
    "variant",
    [
        "different",
        "alias",
        "filter",
        "order",
        "extra",
        "shift",
        "ordinary",
        "competing",
        "tied",
        "intervening",
        "same_turn",
    ],
)
def test_competition_or_a_different_projection_is_not_an_exact_switch(variant):
    bad = _example("original")
    retry = _example()
    fields = retry["result"]["params"]
    if variant == "different":
        retry = _example(name=_NAMES[1])
    elif variant == "alias":
        fields["columns"] = fields["columns"].replace("APP:", "LABEL:")
    elif variant == "filter":
        fields["filter_pattern"] = "narrow"
    elif variant == "order":
        fields["columns"] = ",".join(reversed(fields["columns"].split(",")))
    elif variant == "extra":
        fields["columns"] += ",OTHER:.spec.selector.app"
    elif variant == "shift":
        fields["columns"] = fields["columns"].replace(".metadata.labels.app", ".metadata.labels.team")
    elif variant == "ordinary":
        retry = _example("selector")
    groups = {
        "competing": [[bad], [retry, _example("selector")]],
        "tied": [[bad, deepcopy(bad)], [retry]],
        "same_turn": [[bad, retry]],
        "intervening": [[bad], [_example("selector")], [retry]],
    }
    h = _raw(*groups.get(variant, [[bad], [retry]]))["messages"]
    assert not _changes(h)


def _other(kind="services", *, double=False, namespace="boutique"):
    call = _example("selector")
    result = call["result"]
    params = result["params"]
    body = json.loads(result["data"])
    params["kind"] = kind
    params["namespace"] = body["scope"]["namespace"] = namespace
    if double:
        params["field_selector"] = body["scope"]["field_selector"] = "metadata.name==" + _NAMES[0]
    result["data"] = json.dumps(body)
    return call


@pytest.mark.parametrize("kind,double", [("services", True), ("Service", False), ("svc", True)])
@pytest.mark.parametrize("timing", ["before", "between", "after"])
def test_another_spelling_cannot_be_skipped_when_assigning_an_origin(kind, double, timing):
    bad, other, retry = _example("original"), _other(kind, double=double), _example()
    turns = {
        "before": [[other, bad], [retry]],
        "between": [[bad], [other], [retry]],
        "after": [[bad], [retry, other]],
    }
    assert _changes(_raw(*turns[timing])["messages"]) == []


def test_aliases_can_veto_but_never_create_a_link():
    retry = _example()
    retry["result"]["params"]["field_selector"] = "metadata.name==" + _NAMES[0]
    assert not _changes(_raw([_example("original")], [retry])["messages"])


@pytest.mark.parametrize(
    "namespace,visible",
    [("elsewhere", True), ("boutique", False), (None, False), (" boutique ", False), ("-A", False)],
)
def test_omitted_optional_arguments_do_not_hide_an_independent_change(namespace, visible):
    other = _other(namespace=namespace)
    del other["result"]["params"]["filter_pattern"]
    h = _raw([_example("original")], [other], [_example()])["messages"]
    assert _changes(h) == ([dict(_item(0), turn=3)] if visible else [])


def test_swapped_order_and_mismatched_argument_echo():
    h = _raw([_example("original", n) for n in _NAMES], [_example("label", n) for n in reversed(_NAMES)])[
        "messages"
    ]
    second, first = dict(_item(0), prior_issued=2), dict(_item(1), prior_issued=1)
    assert _changes(h) == [second, first]
    echo = next(m for m in h if m["role"] == "tool" and _NAMES[0] in m["content"])
    echo["content"] = echo["content"].replace(_NAMES[0], _NAMES[1], 1)
    assert _changes(h) == [second]


@pytest.mark.parametrize("mutation", ["omit", "move", "duplicate", "earlier"])
def test_verify_cross_checks_links_against_prefixes(monkeypatch, mutation):
    h = _raw([_example("original")], [_example()])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("demo", h)])
    row = dict(_item(0), issued=2)
    fake = {
        "omit": [],
        "move": [dict(row, prior_issued=9)],
        "duplicate": [row, row],
        "earlier": [dict(row, turn=1)],
    }
    monkeypatch.setattr(observe, "changes", lambda *_: fake[mutation])
    with pytest.raises(ValueError, match="cannot verify"):
        cli.collect(Namespace(stdin=False, verify=True, followup=True))


def test_wrong_or_absent_diagnostic_never_authorizes_a_link():
    bad = _example("original")
    b = json.loads(bad["result"]["data"])
    b["stderr"] = "other warning"
    bad["result"]["data"] = json.dumps(b)
    assert not _changes(_raw([bad], [_example()])["messages"])


def test_current_draft_only_and_correct_archive_position(monkeypatch):
    h = next(h for h, _, missing, _ in cases() if missing == [1])
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("demo", h)])
    opts = Namespace(stdin=False, verify=True, through_turn=2)
    raw = cli.collect(opts)
    opts.followup = True
    report = cli.collect(opts)
    assert "column_changes" not in raw["records"][0]
    record = report["records"][0]
    assert record["column_changes"] == [_item(1)]
    record["archive_by_issued"] = [2, 1, 4, 3]
    result = cli._compact_verified(report, followup=True)
    first, second = result["records"][0]["followups"]
    assert "changes" not in first and second["changes"] == [dict(_item(1), archive=3)]
    out = cli._render_verified(result, report)
    assert "#4（归档 #3） 的第 4 列" in out and "#2（归档 #1）" in out
    for private in ("paymentservice", "shippingservice", "field_selector", "metadata.labels", "SENSITIVE"):
        assert private not in out + json.dumps(result)


def test_cli_separates_an_unresolved_selector_from_a_wrong_configuration(tmp_path):
    h = next(h for h, _, missing, _ in cases() if missing == [0])
    text = _demo(
        tmp_path,
        "--first-verified",
        "--followup",
        "--through-turn",
        "2",
        data={"compacted": False, "messages": h},
    )
    assert "第 2 轮 #3 的第 4 列" in text and "不能核实选择器" in text
    assert "选择器配错" not in text


def test_shared_demo_needs_no_archives_or_kubectl(tmp_path):
    data = json.loads(
        (Path(__file__).resolve().parents[1] / "examples/drift-service-selector.json").read_bytes()
    )
    args = ["--first-verified", "--followup"]
    early = _demo(tmp_path, *args, "--through-turn", "1", data=data)
    assert "本次改读" not in early and "k8s.io/kubectl v0.36.1" in early
    for opts in (["--through-turn", "2"], []):
        text = _demo(tmp_path, *args, *opts, data=data)
        assert text.count("本次改读") == 1
        assert "第 2 轮 #4 的第 4 列" in text and "原请求 #2 的路径" in text
        assert "shippingservice" not in text and "paymentservice" not in text
