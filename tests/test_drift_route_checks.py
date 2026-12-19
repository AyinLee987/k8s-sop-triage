"""Check route counts at submission with synthetic messages only."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_log_stages import page as zero_page
from test_route_counts import END, GET, POD, POST, STAMP, START, create, empty, success

from triage import drift_prompt

PRODUCT = "GET /product"
CURRENCY = "POST /setCurrency"
HEADER = "1 分钟 frontend 日志："
TABLE = HEADER + "GET /product 38 次中 10 次(26.3%)≥100ms"
FIELD = "root_causes.0.evidence.0"


def _product_pages():
    return success(PRODUCT), success(PRODUCT, three=True, total=960, matched=10, available=7)


def _messages(*pages, table=TABLE):
    rows = create(*pages, evidence=[table])["messages"]
    for reply, (status, _, _) in zip(rows[1:-1:2], pages, strict=True):
        reply["status"] = status
    return rows


def _routes(messages):
    original = deepcopy(messages)
    step = drift_prompt.verified_step(messages, phase="answer", compacted=False, with_checks=True)
    assert messages == original
    assert step["phase_actions"] == []
    return step["answer_checks"]["routes"]


def _no_pair(messages):
    review = _routes(messages)
    assert review["compared"] == 0 and review["fields"] == []


def test_pre_time_counts_and_a_time_filtered_control_share_one_field():
    table = TABLE + "，而 POST /setCurrency 29 次 0 次"
    rows = _messages(*_product_pages(), success(CURRENCY), empty(CURRENCY), table=table)
    assert "answer_checks" not in drift_prompt.verified_step(rows, phase="answer", compacted=False)
    review = _routes(rows)
    assert review["state"] == "checked" and review["compared"] == 2
    [field] = review["fields"]
    assert field["field"] == FIELD
    assert "下列各项" in field["note"] and "时间筛选前" in field["note"]
    assert "未限定请求方法" in field["note"] and CURRENCY not in field["note"]
    [row] = field["rows"]
    assert row["route"] == PRODUCT and row["method_filtered"] is False
    assert row["base"] == {
        "issued": 1,
        "turn": 1,
        "visible_from": 2,
        "total": 1200,
        "matched": 38,
        "available": 29,
        "shown": 1,
    }
    assert row["three"] == {
        "issued": 2,
        "turn": 2,
        "visible_from": 3,
        "total": 960,
        "matched": 10,
        "available": 7,
        "shown": 1,
    }
    text = json.dumps(review, ensure_ascii=False)
    for secret in (table, "private", POD, START, END, STAMP, "http.req", "MOCK123456", "[0-9]"):
        assert secret not in text


@pytest.mark.parametrize("route", [CURRENCY, POST])
def test_same_zero_numerator_with_an_identifiable_denominator_and_reversed_arrivals(route):
    table = HEADER + route + " 38 次中 0 次≥100ms"
    rows = _messages(empty(route), success(route), table=table)
    batch = {"role": "assistant", "tool_calls": [rows[0]["tool_calls"][0], rows[2]["tool_calls"][0]]}
    history = [batch, rows[3], rows[1], rows[4]]
    review = _routes(history)
    assert review["compared"] == 1
    [field] = review["fields"]
    [item] = field["rows"]
    assert item["route"] == route and item["method_filtered"] is (route == POST)
    assert item["base"]["issued"] == 2
    assert item["three"] == {
        "issued": 1,
        "turn": 1,
        "visible_from": 2,
        "total": 1200,
        "matched": 0,
        "available": 0,
        "shown": 0,
    }
    history[-1]["content"] = history[-1]["content"].replace("38 次中", "29 次中")
    alternative = _routes(history)
    assert alternative["compared"] == 1 and alternative["fields"] == []


def test_distinct_routes_in_one_field_are_not_separate_answer_decisions():
    table = TABLE + "、POST /cart 38 次 0 次"
    review = _routes(_messages(*_product_pages(), success(POST), empty(POST), table=table))
    assert review["compared"] == 2
    [field] = review["fields"]
    assert field["field"] == FIELD
    assert {row["route"] for row in field["rows"]} == {PRODUCT, POST}


@pytest.mark.parametrize(
    "table",
    [
        "未给出数表",
        "反例：" + TABLE,
        TABLE + "，仅作假设",
        TABLE.replace("1 分钟", "2 分钟"),
        TABLE.replace("26.3%", "99.9%"),
        HEADER + "GET /product 38 次中 7 次≥100ms",
        HEADER + "GET /product 29 次中 10 次≥100ms",
    ],
)
def test_qualified_unrelated_or_mixed_stage_claim_is_not_a_comparison(table):
    _no_pair(_messages(*_product_pages(), table=table))


def test_only_actual_get_witnesses_are_eligible_for_a_get_cart_claim():
    table = TABLE.replace(PRODUCT, GET)
    three = success(GET, three=True, matched=10, available=7)
    assert _routes(_messages(success(GET), three, table=table))["compared"] == 1
    post = success(GET, changes={"http.req.method": "POST"})
    _no_pair(_messages(post, three, table=table))


@pytest.mark.parametrize("broken", ["missing", "duplicate", "damaged_duplicate", "other_window"])
def test_count_agreement_cannot_resolve_missing_or_competing_requests(broken):
    base, three = _product_pages()
    if broken == "missing":
        return _no_pair(_messages(base))
    if broken == "other_window":
        # A second complete pair has a different absolute minute and different counts.
        # It must still participate in the uniqueness check.
        other = []
        for is_three, n in ((False, 24), (True, 6)):
            status, args, data = success(
                PRODUCT, three=is_three, matched=n, available=n - 1, changes={"http.req.id": f"other-{n}"}
            )
            start, end = "2025-12-31T23:55:00Z", "2025-12-31T23:56:00Z"
            args.update(start_time=start, end_time=end)
            other.append((status, args, data.replace(START, start).replace(END, end)))
        return _no_pair(_messages(base, three, *other))
    history = _messages(base, three, base)
    if broken == "damaged_duplicate":
        history[-2]["content"] += "[...]"
    _no_pair(history)


def test_no_data_after_time_filtering_does_not_establish_zero_text_matches():
    table = HEADER + "POST /setCurrency 38 次中 0 次≥100ms"
    status, args, _ = empty(CURRENCY)
    _, data = zero_page(total=1200, matched=4, **args)
    _no_pair(_messages(success(CURRENCY), (status, args, data), table=table))


@pytest.mark.parametrize("damage", ["bad_echo", "wrong_status", "clipped"])
def test_a_matching_number_does_not_rescue_a_damaged_receipt(damage):
    history = _messages(*_product_pages())
    page = history[3]
    if damage == "bad_echo":
        page["content"] = page["content"].replace(POD, "frontend-other", 1)
    elif damage == "wrong_status":
        page["status"] = "no_data"
    else:
        page["content"] += "[...]"
    _no_pair(history)


def test_unreadable_final_does_not_promote_an_embedded_table_to_a_claim():
    history = _messages(*_product_pages())
    history[-1]["content"] = history[-1]["content"][:-1]
    assert _routes(history)["state"] == "not_checked"


def test_veto_conflicting_identity_across_recognized_routes():
    other = success(POST, changes={"http.req.id": "private-key-GET /productFalse"})
    _no_pair(_messages(*_product_pages(), other))


def test_too_many_rows_abstains_instead_of_reporting_a_partial_match():
    history = _messages(*_product_pages())
    content = json.loads(history[-1]["content"])
    content["root_causes"][0]["evidence"] = [TABLE] * 51
    history[-1]["content"] = json.dumps(content)
    assert _routes(history) == {"state": "not_checked", "reason": "limit"}


def test_only_declared_length_is_known_and_missing_exclude_cannot_confirm_a_pair():
    history = _messages(*_product_pages())
    call = history[0]["tool_calls"][0]["function"]
    arguments = json.loads(call["arguments"])
    del arguments["exclude_filter"]
    call["arguments"] = json.dumps(arguments)
    _no_pair(history)


def test_filter_changes_do_not_create_new_cart_reconciliation_pairs():
    from triage import decision_cart_counts

    h = _messages(empty(GET), success(POST, three=True))
    assert not decision_cart_counts.review(h[:-1])["pairs"]


def test_verification_error_cannot_hide_other_reader_status(monkeypatch):
    from triage import decision_route_counts

    def unverified(_history):
        raise ValueError("private")

    monkeypatch.setattr(decision_route_counts, "_pairs", unverified)
    h = _messages(*_product_pages())
    check = drift_prompt.verified_step(h, phase="answer", compacted=False, with_checks=True)["answer_checks"]
    assert check["format"]["readable"]
    assert check["routes"] == {"state": "not_checked", "reason": "unsupported"}


def test_public_example_refers_to_both_requests_and_both_count_stages():
    path = Path(__file__).resolve().parents[1] / "examples/drift-route-counts.json"
    data = json.loads(path.read_bytes())
    [field] = _routes(data["messages"])["fields"]
    assert field["field"] == FIELD
    for marker in ("#1、#2", "38/10", "29/7", "行数不同", "路径", "1000", "待核实"):
        assert marker in field["note"]
