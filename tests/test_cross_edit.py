"""Synthetic, local-only draft edits against the actual count verifier."""

import copy
import json

import pytest
from test_checkout_cross import EVERY, ONLY, fixture

from triage import checkout_cross
from triage.cross_edit import propose
from triage.trajectory import parse_report, review


def inputs(*args, **kwargs):
    record, trace, matrix = fixture(*args, **kwargs)
    return parse_report(record), checkout_cross.inspect(record, trace, matrix)


@pytest.mark.parametrize(
    "prefix,suffix",
    [
        ("", ""),
        (" \t", "  。　"),
        ("下单从 ~12ms 变为约243ms；　", "\t。"),
        ("\t", "； 首页正常。"),
        ("解释了额外耗时：下单从 12.5ms 升至 243ms； ", " ；浏览/首页不受影响，因为它们不经过这一跳。"),
    ],
)
def test_edit_only_exact_count_clause_with_original_whitespace_and_punctuation(prefix, suffix):
    statement = prefix + ONLY + suffix
    report, view = inputs(statement)
    saved = copy.deepcopy((report, view))
    [edit] = propose(report, view)
    assert (report, view) == saved
    replacement = (
        "事后核对本次监控采集的 6 笔请求，耗时 >180 毫秒的 3 笔中，2 笔为下单尝试，1 笔来自其他接口"
    )
    assert edit == {
        "field": "root_causes.0.explains",
        "start": len(prefix),
        "end": len(prefix + ONLY),
        "replacement": replacement,
        "code": "checkout_counts",
        "basis": "sample.matrix",
    }
    revised = statement[: edit["start"]] + edit["replacement"] + statement[edit["end"] :]
    assert revised == prefix + replacement + suffix
    report["root_causes"][0]["explains"] = revised
    assert not propose(report, view)


def test_only_explanations_editable_even_with_identical_denominators_and_repeated_text():
    record, _, matrix = fixture(ONLY, confidence="low")
    report = parse_report(record)
    report["explanation"] = EVERY
    report["root_causes"].append(
        {"object": "private", "cause": ONLY, "explains": ONLY, "evidence": [ONLY, EVERY]}
    )
    report["unexplained"] = [ONLY]
    record["result"] = record["messages"][-1]["content"] = json.dumps(report)
    view = checkout_cross.inspect(record, review(record), matrix)
    assert len(view["findings"]) == 5
    saved = copy.deepcopy((report, view))
    first, second = propose(parse_report(record), view)
    assert (report, view) == saved
    assert first["field"] == "explanation"
    assert EVERY[first["start"] : first["end"]] == EVERY[:-1]
    assert "3 笔下单尝试中，2 笔耗时 >180 毫秒，另有 1 笔耗时 ≤180 毫秒" in first["replacement"]
    assert second["field"] == "root_causes.1.explains"
    assert "1 笔来自其他接口" in second["replacement"]
    assert "private" not in json.dumps([first, second])


def test_same_public_stats_and_report_but_only_refuted_matrix_has_an_edit():
    report, view = inputs()
    other, corroborated = inputs(ONLY, (200, 250, 300), (50, 70, 100))
    assert report == other and view and not corroborated
    assert propose(report, view) and not propose(other, corroborated)


def test_same_ratio_and_review_do_not_establish_the_same_sample():
    original, view = inputs(ONLY, cause="下单延迟增加", evidence=["下单从12ms升至250ms。"])
    previous, another = inputs(ONLY, cause="前一轮压测出现延迟", evidence=["下述分母只针对上一轮。"])
    assert view == another
    assert len(propose(original, view)) == 1
    assert not propose(previous, another)


@pytest.mark.parametrize("label", ["case_A-1", "r3", "paymentservice"])
def test_opaque_cause_identifiers_do_not_become_replacement_text(label):
    [edit] = propose(*inputs(ONLY, cause=label))
    assert label not in edit["replacement"]


@pytest.mark.parametrize(
    "extra", [{"condition": ONLY}, {"evidence": [{"仅在上次": ONLY}]}, {"alternatives": [{"if": ONLY}]}]
)
def test_repeated_ratio_inside_unknown_or_conditional_fields_is_not_an_independent_observation(extra):
    report, view = inputs(ONLY, **extra)
    assert view and not propose(report, view)


@pytest.mark.parametrize(
    "context",
    [
        "前一轮出现延迟",
        "上一批的观察。",
        "其余均正常。这里的分母另取。",
        "与当前样本不同。",
        "本字段与说明使用不同口径。",
        "只看其中一组。其余组未统计。",
        "支付偏慢。已撤 回。",
        "这只是假设。",
        "以用户原话为准。",
        "支付偏慢。转述如下。",
        "阈值满足时才能解除告警。",
        "下单耗时增加。若满足则可执行。",
        "判据＝",
        "x = " + ONLY,
        f"只有“{ONLY}”时才能放行。",
    ],
)
def test_another_field_can_change_the_meaning_of_the_entire_sentence(context):
    for changes in ({"cause": context}, {"evidence": [context]}, {"evidence": context}):
        report, view = inputs(ONLY, **changes)
        assert view and not propose(report, view)


@pytest.mark.parametrize(
    "qualification",
    [
        {"explanation": "推翻此前判断。"},
        {"unexplained": ["上述样本与本轮不一致。"]},
        {"not_causes": [{"object": "frontend", "why": "先前的解释已撤回。"}]},
    ],
)
def test_report_level_qualifications_apply_even_outside_the_root(qualification):
    record, _, matrix = fixture()
    report = {**parse_report(record), **qualification}
    record["result"] = record["messages"][-1]["content"] = json.dumps(report)
    view = checkout_cross.inspect(record, review(record), matrix)
    assert view and not propose(parse_report(record), view)


def test_top_level_explanation_does_not_override_a_scope_restriction_inside_a_root():
    record, _, matrix = fixture("", evidence=["仅引用上轮数据。"])
    report = {**parse_report(record), "explanation": EVERY}
    record["result"] = record["messages"][-1]["content"] = json.dumps(report)
    view = checkout_cross.inspect(record, review(record), matrix)
    assert view and not propose(parse_report(record), view)


@pytest.mark.parametrize(
    "statement,orders,others",
    [
        ("本次监控中所有慢请求都是下单", (100, 250, 300), (50, 70, 200)),
        ("本次监控中所有下单都很慢", (100, 250, 300), (50, 70, 200)),
        (EVERY, (180, 250, 300), (50, 70, 100)),
        ("监控中所有≥180毫秒的请求均来自下单", (100, 250, 300), (50, 70, 180)),
        ("4/6 个超 180ms 请求全部是下单", (180, 250, 300), (50, 70, 200)),
    ],
)
def test_review_only_for_implicit_threshold_boundary_only_or_mismatched_literal_count(
    statement, orders, others
):
    report, view = inputs(statement, orders, others)
    assert view and not propose(report, view)


@pytest.mark.parametrize(
    "statement,detail",
    [
        (
            "监控中所有超过180毫秒的请求均来自下单",
            "耗时 >180 毫秒的 2 笔中，1 笔为下单尝试，1 笔来自其他接口",
        ),
        ("3/6 个≥180ms请求全部是下单", "耗时 ≥180 毫秒的 3 笔中，2 笔为下单尝试，1 笔来自其他接口"),
        ("3/6 笔下单均耗时>=180ms", "3 笔下单尝试中，2 笔耗时 ≥180 毫秒，另有 1 笔耗时 <180 毫秒"),
        (EVERY, "3 笔下单尝试中，1 笔耗时 >180 毫秒，另有 2 笔耗时 ≤180 毫秒"),
    ],
)
def test_non_boundary_counterexamples_preserve_the_literal_operator(statement, detail):
    [edit] = propose(*inputs(statement, orders=(100, 250, 180)))
    assert detail in edit["replacement"]


@pytest.mark.parametrize(
    "changed",
    [
        EVERY,  # The same denominator and exception count but the opposite direction.
        "3/6 个≥180ms请求全部是下单",
        ONLY.replace("3/6", "3/7"),
        ONLY.replace("3/6", "2/6"),
        f"假设{ONLY}",
        f"并非{ONLY}",
        f"“{ONLY}”",
        f"{ONLY}；结论有误",
        f"{ONLY}；{ONLY}",
        f"此前的猜测；{ONLY}；首页正常",
        f"{ONLY}。这个说法不成立。",
        f"警报解除条件={ONLY}。首页正常。",
        f"首页正常；原话为“{ONLY}”。",
        f"{ONLY}；首页正常。仅满足此条件才可恢复。",
    ],
)
def test_never_apply_a_finding_to_a_different_or_qualified_claim(changed):
    report, view = inputs()
    report["root_causes"][0]["explains"] = changed
    assert not propose(report, view)


@pytest.mark.parametrize(
    "change",
    [
        {"field": "root_causes.00.explains"},
        {"field": "root_causes.0.cause"},
        {"boundary_only": None},
        {"denominator": 4},
        {"counterexamples": True},
        {"counterexamples": 0},
        {"counterexamples": 4},
    ],
)
def test_wrong_field_scope_or_impossible_counts_are_not_edits(change):
    report, view = inputs()
    view["findings"][0].update(change)
    assert not propose(report, view)
