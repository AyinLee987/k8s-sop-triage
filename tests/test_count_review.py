"""Only synthetic numerical claims. No model, annotation or data dependencies."""

import json
from copy import deepcopy

import pytest
from test_route_counts import END, GET, POD, POST, START, create, empty, success
from test_timeline_notes import item
from test_trajectory_draft import load, prepare_one

from triage import count_review as cr
from triage.reviewer import packet
from triage.trajectory import review

WHY = "POST /cart(AddItem) 38 次全部 1ms、0 次 >100ms"
HEADER = "1 分钟 frontend 日志："
TALLY = HEADER + "GET /cart 38 次中 10 次(26.3%)≥100ms，而 POST /cart 38 次 0 次"


def inspect(raw):
    return cr.inspect(raw, review(raw))


def evidence(*, why=WHY, table=TALLY):
    return create(
        success(),
        empty(),
        success(GET),
        success(GET, three=True, total=968, matched=10, available=7),
        why=why,
        evidence=[table],
    )


def test_private_notes_show_the_observation_not_a_grade_or_edit(tmp_path):
    raw = evidence(why="Pod 资源正常；cart 类调用实测不慢：" + WHY + "，GET /cart 另查")
    before = deepcopy(raw)
    view = inspect(raw)
    assert view["report_turn"] == 5
    get, post = view["items"]
    assert get["base"]["call"] == 3 and post["base"]["call"] == 1
    assert len(get["references"]) == 1 and len(post["references"]) == 2
    assert post["visible_from"] == 3 and get["visible_from"] == 5
    text = cr.markdown(view)
    assert "#1 · 1200 → 38 → 29 → 1" in text
    assert "#2 · 1200 → 0 → 0 → 0" in text
    assert "两次输入行数不同" in text and "未限定方法" in text
    assert "38 次全为 1 毫秒" in text and "三位数模式没有匹配" in text
    assert "只按购物车路径搜索的条件" in text and "不能断定" in text
    assert "1000 毫秒" in text and cr.markdown(None) == ""
    _, batch, plan = prepare_one(tmp_path, raw)
    assert not plan.exists()
    assert load(plan.with_name("counts.json")) == view
    assert load(batch / "local/summary.json")["counts_notes"] == 1
    assert load(batch / "packets" / f"{plan.parent.name}.json") == packet(review(raw), plan.parent.name)
    section = item(raw, "duration_scope")
    assert section["calls"] == [1, 2] and section["focus_turn"] == 5
    assert section["claim"] == "not_causes.0.why" and "draft_field" not in section
    assert section["suggestion"] == cr.suggestion(post)
    table = item(raw, "route_counts")
    assert table["calls"] == [3, 4, 1, 2] and table["claim"] == "root_causes.0.evidence.0"
    output = text + json.dumps([section, table, view], ensure_ascii=False)
    for token in ("private", POD, "[0-9]", START, END, "http.req.id", WHY, TALLY):
        assert token not in output
    assert raw == before


@pytest.mark.parametrize(
    "table",
    [
        "2 分钟 frontend 日志：POST /cart 38 次中 0 次≥100ms",
        HEADER + "POST /cart 38 次中 0 次(90%)≥100ms",
        HEADER + "POST /cart 38 次中 0 次≥100ms，POST /cart 38 次 0 次",
        HEADER + "POST /cart 38 次中 0 次(0%)",
        HEADER + "GET /cart 38 次中 7 次≥100ms",  # mixed stages
        HEADER + "GET /cart 29 次中 10 次≥100ms",
        HEADER + "GET /cart 29 次中 7 次≥100ms，上述错误",
        "反例：" + TALLY,
        None,
        34,
        {},
        [],
    ],
)
def test_no_false_citation_from_invalid_or_mixed_table(table):
    assert inspect(evidence(why="CPU 正常", table=table)) is None


@pytest.mark.parametrize(
    "why",
    [
        "未核实：" + WHY,
        "上轮：" + WHY,
        "这是反例：" + WHY,
        "不支持以下说法：" + WHY,
        "另一实例的 45 分钟数据：" + WHY,
        "只在 1 分钟数据中：" + WHY,
        "陈述：" + WHY,
        "假设：" + WHY,
        WHY + "。有误",
        WHY + "。" + WHY,
        WHY.replace("38", "29"),
        WHY.replace("100ms", "99ms"),
        WHY.replace("全部", "部分"),
        WHY.replace("POST /cart", "GET /cart"),
        WHY.replace("1ms", "101ms"),
        WHY.replace("0 次", "2 次"),
        "前一次压测：" + WHY,
        "",
        None,
        {},
    ],
)
def test_ambiguous_denominator_quote_question_threshold_or_context(why):
    assert inspect(evidence(why=why, table=None)) is None


def test_why_and_table_can_refer_to_different_stages():
    table = HEADER + "POST /cart 29 次中 0 次(0%)≥100ms"
    view = inspect(evidence(table=table))
    [post] = view["items"]
    assert len(post["references"]) == 2
    text = cr.markdown(view)
    assert "root_causes.0.evidence.0 时间筛选后" in text
    assert "not_causes.0.why 文本匹配" in text


def test_foreign_source_mismatch_and_missing_observations():
    raw = create(success(), empty(), why=WHY)
    assert inspect(raw)["items"][0]["route"] == POST
    for k in [0, 1]:
        tampered = deepcopy(raw)
        tampered["tool_calls"][k]["result"]["data"] += " "
        assert inspect(tampered) is None
    missing = create(success(), why=WHY)
    assert inspect(missing) is None
    assert inspect(create(success(), empty(), empty(), why=WHY)) is None
    assert cr.inspect(raw, {"state": "abstain"}) is None
    raw["record_only"] = True
    assert inspect(raw) is None


def test_other_visible_duration_is_cited_without_assuming_the_same_snapshot():
    raw = create(success(), success(three=True), why=WHY)
    view = inspect(raw)
    assert "另一条同路由记录耗时 109 毫秒" in cr.markdown(view)
    assert "没有匹配" not in cr.suggestion(view["items"][0])
    assert "未确认同一快照" in cr.markdown(view)


def test_nonpost_or_unfamiliar_label_can_never_inject_a_route_into_output():
    text = HEADER + "POST /cart?info=private 38 次中 0 次≥100ms"
    assert inspect(evidence(table=text, why="")) is None
