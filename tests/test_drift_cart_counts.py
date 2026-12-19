"""Only link checked, fresh counts. Never infer a GET count or turn an unknown into a failure."""

import json
from copy import deepcopy

import pytest
from test_drift_verified_prompt import _boundaries
from test_route_counts import GET, POST, create, empty, success

from scripts import drift_cart_counts as audit
from triage import decision_cart_counts as counts
from triage import route_counts


def _all():
    return create(
        success(POST, matched=273, available=222),
        success(GET, three=True, matched=101, available=85),
        success(GET, matched=775, available=641),
        empty(POST),
    )


def _join(raw):
    rows = raw["messages"]
    calls = [r["tool_calls"][0] for r in rows[:-1:2]]
    messages = [{"role": "assistant", "tool_calls": calls}, *reversed(rows[1:-1:2]), rows[-1]]
    raw["messages"] = messages
    return messages[:-1]


def _separate(raw):
    rows = raw["messages"]
    return [counts.review(rows[:i]) for i in range(2, len(rows), 2)]


def test_path_counts_are_not_get_counts_and_three_digits_are_not_a_slow_threshold():
    raw = _all()
    baseline = deepcopy(raw)
    first, second, base, three = _separate(raw)
    assert raw == baseline and not first["pairs"] and not second["pairs"]
    [a], [b] = base["pairs"], three["pairs"]
    assert a["path"] == {
        "issued": 3,
        "turn": 3,
        "visible_from": 4,
        "matched": 775,
        "total": 1200,
        "shown": 1,
        "available": 641,
    }
    assert a["post"]["issued"] == 1 and a["post"]["available"] == 222
    assert not a["three_digits"] and b["three_digits"]
    for pair in (a, b):
        note = pair["note"]
        assert "仅凭回包" in note and "窗内记录相同" in note and "筛选准确" in note
        assert "每笔一行且只有 GET 和 POST" in note and "才能相减" in note
        assert "未核实两次读取" not in note and "不能直接相减" not in note
    assert "419" not in a["note"] and "路径查询的原始输入" in a["note"]
    assert "耗时" not in a["note"] and "毫秒" not in a["note"]
    assert "三位数耗时的 GET 数" in b["note"] and "实际耗时" in b["note"]
    assert "1000" in b["note"] and b["path"]["available"] == 85
    assert b["post"]["shown"] == 0 and b["post"]["issued"] == 4
    assert not any(s in str([a, b]) for s in ("private", "filter", "boutique", "http.req", "/server"))


def test_reverse_arrivals_public_observer_and_fresh_prefix_only():
    raw = _all()
    prefix = _join(raw)
    expected = counts.review(prefix)
    assert [r["path"]["issued"] for r in expected["pairs"]] == [2, 3]
    h = [{"role": "system", "content": "start"}, {"role": "user", "content": "question"}, *raw["messages"]]
    # Use the same omitted optional fields as the provider's wire format.
    for call in h[2]["tool_calls"]:
        call["type"] = "function"
    actor, rows, _ = next(_boundaries(h))
    read = actor.cart_count_checks
    seen = read(rows, compacted=False)
    assert seen == expected and not actor.first_verified
    seen["pairs"].clear()
    assert read(rows, compacted=False) == expected
    assert read(rows, compacted=True) is None and read(rows[:-1], compacted=False) is None
    rows[2]["tool_calls"].reverse()
    assert read(rows, compacted=False) is None


@pytest.mark.parametrize(
    "other",
    [
        success(GET, three=True),
        success(GET, term=route_counts.ROUTES[GET] + " "),
        success(GET, start_time="-60", end_time=None),
        success(GET, namespace="other"),
        success(GET, limit=True),
        success(GET, pod_name="frontend-other"),
        success(GET, exclude_filter="filtered"),
        success(GET, changes={"http.req.path": "/cart/checkout"}),
        success(GET, changes={"http.req.id": "private-key-POST /cartFalse"}),
        success(GET, changes={"timestamp": "2023-01-01T00:00:00Z"}),
    ],
)
def test_other_or_conflicting_read_is_not_the_complement(other):
    assert not _separate(create(success(), other))[-1]["pairs"]


@pytest.mark.parametrize("fault", ["counts", "clipped", "status", "empty_status", "echo", "id"])
def test_damaged_or_ambiguous_receipts_do_not_authorize_a_comparison(fault):
    rows = create(success(GET, three=True), empty())["messages"][:-1]
    if fault == "counts":
        # 38 and 39 out of 1200 both print 3.2%. Use a detectable inconsistency.
        rows[1]["content"] = rows[1]["content"].replace("Matched: 38", "Matched: 40")
    elif fault == "clipped":
        rows[1]["content"] += "[...]"
    elif fault == "status":
        rows[1]["status"] = "no_data"
    elif fault == "empty_status":
        rows[3]["status"] = "success"
    elif fault == "echo":
        rows[3]["content"] = rows[3]["content"].replace("boutique", "other", 1)
    else:
        rows[1]["tool_call_id"] = "missing"
        with pytest.raises((ValueError, KeyError)):
            counts.review(rows)
        return
    assert not counts.review(rows)["pairs"]


def test_repeats_do_not_borrow_an_earlier_page_or_duplicate_a_notice():
    assert not _separate(create(success(), success(), success(GET)))[-1]["pairs"]
    assert not _separate(create(success(), success(GET), success("GET /")))[-1]["pairs"]


@pytest.mark.parametrize(
    "stamp,allowed",
    [
        ("2025-12-31T23:57:59Z", False),
        ("2025-12-31T23:58:59Z", False),
        ("2025-12-31T23:59:00Z", True),
        ("2025-12-31T23:59:01Z", True),
    ],
)
def test_zero_post_requires_the_entire_requested_window_to_have_elapsed(stamp, allowed):
    rows = create(success(GET, three=True), empty())["messages"][:-1]
    rows[3]["content"] = rows[3]["content"].replace("2026-01-01T00:00:00Z", stamp)
    assert bool(counts.review(rows)["pairs"]) is allowed


def test_cross_filter_conflict_vetoes_both_pairs_but_not_an_earlier_clean_prefix():
    collision = success(GET, three=True, changes={"http.req.id": "private-key-POST /cartFalse"})
    incompatible = _separate(create(success(POST), collision, success(GET), empty(POST)))
    assert all(not batch["pairs"] for batch in incompatible)
    later = _separate(create(success(POST), success(GET), collision, empty(POST)))
    assert later[1]["pairs"] and not later[-1]["pairs"]


def test_omitted_null_cannot_make_a_competing_page_disappear():
    rows = create(success(), success(), success(GET))["messages"][:-1]
    fn = rows[2]["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    del params["exclude_filter"]
    fn["arguments"] = json.dumps(params)
    assert not counts.review(rows)["pairs"]
    assert not counts.review(rows[2:])["pairs"]


def test_different_investigation_not_linked():
    rows = create(success(), success(GET))["messages"][:-1]
    rows.insert(2, {"role": "user", "content": "different task"})
    with pytest.raises(ValueError):
        counts.review(rows)


def test_path_filter_can_show_a_post_witness():
    page = success(POST, term=route_counts.ROUTES[GET])
    [record] = _separate(create(success(POST), page))[-1]["pairs"]
    assert record["path"]["issued"] == 2


def test_rounded_percentage_cannot_certify_a_counter_against_archived_bytes():
    # 38 and 39 out of 1200 both display as 3.2%.
    raw = create(success(POST), success(GET, three=True), success(GET), empty(POST))
    raw["messages"][1]["content"] = raw["messages"][1]["content"].replace("Matched: 38", "Matched: 39")
    batches = _separate(raw)
    assert batches[2]["pairs"][0]["post"]["matched"] == 39
    with pytest.raises(ValueError):
        audit._match(raw["messages"], raw["tool_calls"], batches)


@pytest.mark.parametrize("damage", [None, "counter", "origin", "missing", "replay", "extra", "note", "bool"])
def test_independent_archive_validation(damage):
    raw = _all()
    batches = _separate(raw)
    raw["tool_calls"].reverse()
    if damage is None:
        a, b = audit._match(raw["messages"], raw["tool_calls"], batches)
        assert a["path"]["archive"] == 2 and b["post"]["archive"] == 1
        return
    if damage == "extra":
        batches[2]["pairs"][0]["raw"] = "private"
    if damage == "note":
        batches[-1]["pairs"][0]["note"] = "corrupt"
    if damage == "bool":
        batches[0]["through_turn"] = True
    if damage == "counter":
        batches[2]["pairs"][0]["path"]["available"] += 1
    if damage == "origin":
        batches[2]["pairs"][0]["post"]["issued"] = 3
    if damage == "missing":
        batches[-1]["pairs"].clear()
    if damage == "replay":
        batches[-1]["pairs"] *= 2
    with pytest.raises(ValueError):
        audit._match(raw["messages"], raw["tool_calls"], batches)
