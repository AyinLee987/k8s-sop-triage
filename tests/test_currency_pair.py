"""An unsent answer, a batch with out-of-order replies, and no call archive."""

import json
from copy import deepcopy

import pytest
from test_currency_draft import bound
from test_currency_timing import FRONT, HOME_ID, LIST, MONEY, currency, logs
from test_decision_preview_observer import _model, _walk

from scripts import decision_previews as cli
from triage import currency_pair as pair
from triage import decision_previews, tool_evidence


def _history(*extras):
    return bound(extras, reverse=True)["messages"]


def _check(rows):
    before = deepcopy(rows)
    check = pair.review(rows[:-1], rows[-1])
    assert before == rows
    return check


def test_verified_pair_and_out_of_order_arrivals():
    rows = _history()
    note = _check(rows)
    assert note["state"] == "check_only"
    assert note["turn"] == note["context_from"] == 2
    assert note["fields"] == ["root_causes.0.evidence.0", "root_causes.0.evidence.1"]
    assert note["pair"] == {
        "home": [5, 7],
        "order": [1, 4],
        "relation": "order_first",
        "distance_ns": 782000000,
    }
    assert note["list_line"] == 5 and note["converted_line"] == 9
    assert [(r["issued"], r["returned"]) for r in note["sources"].values()] == [(1, 3), (2, 2), (3, 1)]
    text = pair.describe(note)
    assert "未展示" in text and "跨服务时钟未校准" in text and "782.000000" in text
    for private in (
        "private",
        "2027-02",
        HOME_ID[:8],
        "03:04:",
        "pod_name",
        "request started",
        "transaction_id",
    ):
        assert private not in str(note) + text
    off = decision_previews.inspect(rows)
    on = decision_previews.inspect(rows, evidence=True)
    assert on.pop("currency_pair_check") == note and on == off
    assert "currency_pair_check" not in decision_previews.inspect(rows[:-4], evidence=True)


def test_observer():
    rows = _history()
    for active in (False, True):
        observer, _ = _walk(rows, "answer", evidence=active)
        assert observer.currency_pair_check == (_check(rows) if active else None)
        observer.inspect_choices(_model(rows[-1]))
        assert observer.currency_pair_check is None


def test_renderer(monkeypatch):
    from argparse import Namespace

    rows = _history()
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [(None, rows)])
    report = cli.collect(Namespace(scope="answer", evidence=True))
    text = cli.render(report)
    assert pair.describe(_check(rows)) in text
    assert "发出 #1、回包 #3" in text and "private" not in text
    assert report["selected"] == 0 and not report["reviews"]


@pytest.mark.parametrize("index", [1, 2, 3])
def test_reject_missing_or_unbound_reply(index):
    h = _history()
    for change in ("truncate", "status", "identity", "header", "echo"):
        rows = deepcopy(h)
        rep = rows[index]
        if change == "truncate":
            rows.pop(index)
        elif change == "status":
            rep["status"] = "error"
        elif change == "identity":
            rep["tool_call_id"] = "other"
        elif change == "header":
            rep["content"] = rep["content"].split(tool_evidence._END)[1]
        else:
            rep["content"] = rep["content"].replace("boutique", "other", 1)
        assert _check(rows) is None


def test_abstain_on_conflicting_pages():
    assert _check(_history((FRONT, logs()[FRONT]))) is None
    assert _check(_history((MONEY, [currency(1319, LIST)]))) is None
    assert _check(_history((MONEY, [dict(currency(1200), pid=997)]))) is None
    assert _check(_history((MONEY, [dict(currency(1200), trace_id="private")]))) is None


def test_no_match_on_different_or_duplicate_claim():
    for change in ("object", "role", "mechanism", "duplicate", "missing", "different"):
        h = _history()
        d = json.loads(h[-1]["content"])
        item = d["root_causes"][0]
        if change == "duplicate":
            item["evidence"] *= 2
        elif change == "missing":
            item["evidence"].pop()
        elif change == "different":
            item["evidence"][0] = item["evidence"][0].replace(HOME_ID[:8], "12345678")
        else:
            item[change] = "other"
        h[-1]["content"] = json.dumps(d)
        assert _check(h) is None


def test_rejected_call_never_supplies_a_log_page():
    rows = _history()
    cid = "rejected"
    meta = {"tool_name": "fetch_pod_logs", "tool_call_id": cid}
    rows[0]["tool_calls"].append({"id": cid, "function": {"name": "fetch_pod_logs", "arguments": "{"}})
    rows.insert(
        1,
        {
            "role": "tool",
            "name": "fetch_pod_logs",
            "tool_call_id": cid,
            "content": tool_evidence._META
            + json.dumps(meta)
            + 'Tool call failed: Missing param "namespace":\n\n',
        },
    )
    assert _check(rows)["sources"]["frontend"]["returned"] == 4
    rows[1]["content"] += "additional text"
    assert _check(rows) is None


def test_inconsistent_frontend_or_interrupted_choice():
    rows = _history()
    rows[3]["content"] = rows[3]["content"].replace(HOME_ID, "other", 1)
    assert _check(rows) is None
    rows = _history()
    rows[3]["content"] = rows[3]["content"].replace('"request started"', '"request started", "pid": 701', 1)
    assert _check(rows) is None
    rows = _history()
    rows.insert(-1, {"role": "user", "content": "new question"})
    assert _check(rows) is None
    rows = _history()
    rows[-1]["tool_calls"] = [{"id": "other", "function": {"name": "fetch_pod_logs", "arguments": "{}"}}]
    assert _check(rows) is None
