from copy import deepcopy
from itertools import permutations

import pytest
from test_checkout_exclusions import _GROUP, _PAID, log, reply
from test_incident_overview import _page
from test_incident_payment import _check, sample
from test_series_followup import _payment
from test_trajectory_draft import prepare_one

from triage import incident_payment, trajectory


def archive(pages=None, gap=_PAID):
    raw = sample(*(pages or [log()]))
    msg = reply(_GROUP + ", paymentservice", gap=gap, roots=["frontend"])
    raw["messages"][-1] = msg
    raw["result"] = msg["content"]
    return raw


@pytest.mark.parametrize("delivered", tuple(permutations(range(3))))
@pytest.mark.parametrize("stored", tuple(permutations(range(3))))
def test_attachment_uses_actual_reply_and_archive(delivered, stored):
    raw = archive([_payment(), log(), _payment(limit=40)])
    messages = raw["messages"]
    batch = messages[1]
    batch["tool_calls"] += messages[3]["tool_calls"] + messages[5]["tool_calls"]
    raw["messages"] = [messages[0], batch, *(messages[2 * i + 2] for i in delivered), messages[-1]]
    raw["tool_calls"] = [raw["tool_calls"][i] for i in stored]
    before = deepcopy(raw)
    note = _check(raw)
    src = note["checkout"]["source"]
    assert (src["issued"], src["returned"], src["call"]) == (2, delivered.index(1) + 1, stored.index(1) + 1)
    assert (src["turn"], src["visible_from"], note["turn"]) == (1, 2, 2)
    assert raw == before


@pytest.mark.parametrize(
    "damage",
    [
        "status",
        "name",
        "body",
        "missing",
        "record_only",
        "num_compactions",
        "log_feedback_mode",
        "signature",
        "changed",
        "terminal",
        "event",
        "unlinked",
    ],
)
def test_inconsistent_or_ineligible_evidence_is_silent(damage):
    raw = archive()
    trace = trajectory.review(raw)
    result = raw["tool_calls"][0]["result"]
    if damage == "status":
        result["status"] = "error"
    elif damage == "name":
        result["tool_name"] = "other"
    elif damage == "body":
        result["data"] += "extra"
    elif damage == "missing":
        result.pop("data")
    elif damage == "signature":
        raw["messages"][-1]["thought_signature"] = "private"
    elif damage == "changed":
        result["params"]["pod_name"] = "secret"
    elif damage == "terminal":
        raw["result"] += "different"
    elif damage == "event":
        trace["events"][0]["visible_from"] = 1
    elif damage == "unlinked":
        raw["tool_calls"][0]["tool_call_id"] = "unknown"
    else:
        raw[damage] = 1
    assert incident_payment.inspect(raw, trace) is None


def test_ambiguous_page_or_abbreviated_marker_not_promoted_to_overview():
    assert not _check(archive([log(), log()]))
    assert not _check(archive(gap=_PAID.replace("payment went through", "payment")))
    assert not _check(archive(gap=_PAID.replace("868", "867")))


@pytest.mark.parametrize("chat", [True, False])
def test_single_local_report_includes_known_methods_only(tmp_path, chat):
    raw = archive([log(omitted=2)])
    if chat:
        raw["analysis"] = raw.pop("result")
        raw["conversation_history"] = raw.pop("messages")
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert "哪些排除理由还缺下单计时" in text
    assert "支付前的证据还缺什么" not in text
    for term in (
        "第 2 轮",
        "183–868",
        "unexplained.0",
        "not_causes.0.why",
        "GetProduct",
        "Charge",
        "另有 2 行",
        "不能确认同一订单",
        "第 2 轮可见",
    ):
        assert term in text
    for secret in (
        "private",
        "paymentservice",
        "emailservice",
        "2026-",
        "PlaceOrder|",
        "boutique/deployment",
    ):
        assert secret not in text


def test_multiple_log_pairings_are_not_reported_as_unique():
    raw = archive([log(order=(0, 0, 1, 1), times=(0, 20, 203, 868))])
    page = incident_payment.markdown(_check(raw))
    assert "2 种页内配法中有 1 种" in page and "唯一" not in page
