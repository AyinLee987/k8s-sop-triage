"""Detailed queue outcomes refine one existing reviewed link at a time."""

from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, ITERATE, REQUIRED, query
from test_endpoint_retry import BOTH, FINAL, PORTS
from test_review_queue_outcomes import _notes
from test_tool_followup_receipts import _damage
from test_tool_localization_query import _raw

from scripts import review_queue
from triage import endpoint_groups, tool_outcome

_BOTH = REQUIRED.replace("| .port]", "| {port,protocol}]")
_PROTOCOL = REQUIRED.replace("| .port]", "| {protocol}]")
_NUMBER = ".items[]|{p:[.ports[] | .port]}"


def _start(expr):
    return query(expr, err=BAD_IP if expr == BOTH else ITERATE)


def _numbers():
    return query(_NUMBER, [{"p": [8080]}])


def _records(protocol="TCP"):
    return query(FINAL, [{**PORTS[0], "p": [{"port": 8080, "protocol": protocol}]}])


@pytest.mark.parametrize(
    "expr,fields,missing",
    [
        (REQUIRED, ["port_number"], []),
        (_BOTH, ["port_number"], ["protocol"]),
        (_PROTOCOL, [], ["protocol"]),
        (BOTH, [], ["addresses", "port_record"]),
    ],
)
def test_numbers_do_not_certify_protocol_or_an_original_record(expr, fields, missing):
    raw = _raw([_start(expr)], [_numbers()])
    (before,) = tool_outcome.review(raw)["rows"]
    (hint,), text = _notes(raw)
    (link,) = deepcopy(hint["after"]["links"])
    assert link.pop("requested") == {"fields": fields, "missing": missing}
    assert [link] == before["links"] and link["fields"] == ["ports"]
    assert ("本页未核实传输协议" in text) == ("protocol" in missing)
    assert "有传输协议" not in text and "有原始端口对象" not in text


@pytest.mark.parametrize("protocol,valid", [("TCP", True), ("SCTP", True), (None, False), ("private", False)])
def test_protocol_must_be_verifiable(protocol, valid):
    raw = _raw([_start(_BOTH)], [_records(protocol)])
    (hint,), text = _notes(raw)
    assert ("有端口号和传输协议" in text) == valid
    assert ("本页未核实传输协议" in text) != valid
    assert hint["after"]["links"][0]["fields"] == ["ports"]


def test_reverse_archive_and_a_shared_page_do_not_collapse_distinct_intents():
    raw = _raw([_start(BOTH), _start(REQUIRED), _start(_BOTH)], [_records()])
    raw["tool_calls"].reverse()
    hints, text = _notes(raw)
    assert text.count("事后对照　调用 1 ") == 1
    assert "事后对照　调用 1 在第 2 轮发出（发出序号 4），第 3 轮可见。" in text
    assert "对应原调用 4，有原始端口对象，本页未核实地址" in text
    assert "对应原调用 3，有端口号。" in text and "对应原调用 2，有端口号和传输协议。" in text
    assert all(h["after"]["links"][0]["issued"] == 4 for h in hints)
    entry = review_queue.local_entry(raw)
    assert "有端口号和传输协议" in review_queue.first_visible(entry)


def test_parallel_and_damaged_receipts_cannot_supply_an_attribute():
    parallel = _raw([_start(_BOTH), _records()])
    (hint,), _ = _notes(parallel)
    assert not hint["after"]["links"]
    raw = _raw([_start(_BOTH)], [_records()])
    _damage(raw, 2, "result.data")
    _, text = _notes(raw)
    assert "有端口号和传输协议" not in text


@pytest.mark.parametrize("defect", ["unavailable", "origin", "page", "timing", "duplicate"])
def test_failed_detailed_join_keeps_the_explicitly_limited_comparison(monkeypatch, defect):
    raw = _raw([_start(_BOTH)], [_records()])
    view = endpoint_groups.inspect(raw, detailed=True)
    (group,) = view["groups"]
    if defect == "unavailable":
        view["state"] = "abstain"
    elif defect == "origin":
        group["errors"][0]["turn"] += 1
    elif defect == "page":
        group["pages"][0]["visible_from"] += 1
    elif defect == "timing":
        group["pages"][0]["timing"][0]["relation"] = "together"
    else:
        group["pages"] *= 2
    monkeypatch.setattr(endpoint_groups, "inspect", lambda raw, detailed: view)
    (hint,), text = _notes(raw)
    assert "仅按端口号对照" in text and "有端口号和传输协议" not in text
    assert "requested" not in hint["after"]["links"][0]


def test_only_local_overview_and_queue_receive_evidence_details(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from test_review_queue_cli import _files

    from scripts import review_outcomes, trajectory_review

    path = tmp_path / "trace.json"
    path.write_text(json.dumps(_raw([_start(_BOTH)], [_numbers()])), encoding="utf8")
    monkeypatch.setattr(trajectory_review.uuid, "uuid4", lambda: SimpleNamespace(hex="2" * 32))
    a, b = tmp_path / "full", tmp_path / "fallback"
    trajectory_review.prepare(path, a, review_queue=True)
    monkeypatch.setattr(review_outcomes, "_requested", lambda *_: {})
    trajectory_review.prepare(path, b, review_queue=True)
    actual, base = _files(a), _files(b)
    assert actual.keys() == base.keys()
    assert {k for k in actual if actual[k] != base[k]} == {
        "local/overview.md",
        "local/queue.json",
        "local/queue.md",
    }
    for name in ("local/overview.md", "local/queue.md"):
        assert "有端口号，本页未核实传输协议" in actual[name].decode("utf8")
