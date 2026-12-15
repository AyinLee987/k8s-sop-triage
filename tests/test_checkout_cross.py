"""Counterfactual monitor samples with identical user messages and visible log pages."""

import copy
import json
from itertools import product
from types import SimpleNamespace

import pytest
from test_failure_timing import ELAPSED, ok
from test_frontend_failures import SECRET, done, text, trace

from triage import checkout_cross as cross
from triage import remediate
from triage.kube import KubeResult
from triage.symptom_scope import MARKER
from triage.trajectory import review

ONLY = "3/6 个超 180ms 请求全部是下单"
EVERY = "本次监控窗口中，所有下单请求都超过 180 毫秒。"


def observation(orders, others):
    rows = [ok(f"order{i}", ms=ms) for i, ms in enumerate(orders)]
    rows += [done(f"other{i}", **{ELAPSED: ms, "http.resp.status": 200}) for i, ms in enumerate(others)]
    body = text(rows)
    result = []

    def run(*_):
        return KubeResult(True, body)

    stats = remediate.observe(
        SimpleNamespace(_run=run),
        "start",
        min_seconds=0,
        max_seconds=0,
        sleep=pytest.fail,
        on_sample=lambda _, rows, body: result.append(cross.count(rows)),
    )
    (matrix,) = result
    return {**stats, "seconds": 175}, matrix


def fixture(statement=ONLY, orders=(100, 250, 300), others=(50, 70, 200), **extra):
    stats, matrix = observation(orders, others)
    # Expose only the rows shared by the paired experiments.
    record = trace([ok("order1", ms=250), done("other0", **{ELAPSED: 50, "http.resp.status": 200})])
    prompt = MARKER + remediate.describe(stats, checkout=True)
    record["before"] = stats
    record["messages"].insert(0, {"role": "user", "content": prompt})
    report = {"root_causes": [{"object": "frontend", "cause": SECRET, "explains": statement, **extra}]}
    record["result"] = record["messages"][-1]["content"] = json.dumps(report)
    return record, review(record), matrix


def find(*args, **kwargs):
    return cross.inspect(*fixture(*args, **kwargs))


def test_same_summary_and_same_visible_rows_can_reverse_both_universal_claims():
    a = fixture(ONLY, (200, 250, 300), (50, 70, 100), evidence=[EVERY])
    b = fixture(evidence=[EVERY])
    assert a[:2] == b[:2]
    assert a[2] == {"checkout": [0, 0, 3], "other": [3, 0, 0]}
    assert b[2] == {"checkout": [1, 0, 2], "other": [2, 0, 1]}
    saved = copy.deepcopy(b)
    assert cross.inspect(*a) is None
    view = cross.inspect(*b)
    assert b == saved
    assert [
        (row["kind"], row["field"], row["denominator"], row["counterexamples"]) for row in view["findings"]
    ] == [
        ("only_checkout", "root_causes.0.explains", 3, 1),
        ("all_checkout_slow", "root_causes.0.evidence.0", 3, 1),
    ]
    rendered = cross.markdown(view)
    assert "1 笔来自下单以外" in rendered and "2 笔耗时 >180" in rendered
    for secret in (SECRET, "frontend", "2026-", ONLY, EVERY, "other0", "order1"):
        assert secret not in json.dumps(view, ensure_ascii=False) + rendered
    assert not cross.markdown(None)


def test_exact_boundary_requires_separate_counts_by_path():
    ge = "本次监控中所有≥180毫秒的请求均来自下单接口"
    a = fixture(ONLY, (180, 250, 300), (50, 70, 100), evidence=[EVERY, ge])
    b = fixture(ONLY, (100, 250, 300), (50, 70, 180), evidence=[EVERY, ge])
    assert a[:2] == b[:2]
    left, right = cross.inspect(*a), cross.inspect(*b)
    assert left["exactly_180ms"] == right["exactly_180ms"] == 1
    assert [(r["kind"], r["threshold"], r["boundary_only"]) for r in left["findings"]] == [
        ("all_checkout_slow", "gt", True)
    ]
    assert [(r["kind"], r["threshold"], r["boundary_only"]) for r in right["findings"]] == [
        ("all_checkout_slow", "gt", False),
        ("only_checkout", "ge", True),
    ]
    assert "仅涉及恰好 180" in cross.markdown(left)


def test_literal_strict_threshold_uses_actual_denominator_not_a_copied_monitor_count():
    view = find("4/6 个超 180ms 请求全部是下单", (180, 250, 300))
    assert view["slow_180ms"] == 4 and view["exactly_180ms"] == 1
    [claim] = view["findings"]
    assert claim["denominator"] == 3 and claim["counterexamples"] == 1
    assert not find("本次监控中所有下单都>=180ms", (180, 250, 300))
    assert not find("本次监控中所有下单都很慢", (180, 250, 300))
    assert not find("本次监控中全部慢请求都来自下单", others=(50, 70, 180))


def test_numeric_fraction_alone_must_match_both_public_counts():
    view = find("20/482 个超 180ms 请求全部是下单", (100, 250, 300), [50] * 461 + [200] * 18)
    assert view["requests"] == 482 and view["slow_180ms"] == 20
    assert view["findings"][0]["counterexamples"] == 18


@pytest.mark.parametrize(
    "statement",
    [
        "本次监控中全部慢请求都来自下单",
        "监控显示慢请求全部是下单请求。",
        "这次监控摘要中，3 个超过180毫秒的请求均为下单",
        "3 / 6 个慢请求全都来自/cart/checkout",
    ],
)
def test_affirmative_routing_claims(statement):
    [claim] = find(statement)["findings"]
    assert claim["kind"] == "only_checkout" and claim["counterexamples"] == 1


@pytest.mark.parametrize(
    "statement",
    [
        "本次监控中所有下单都很慢",
        "监控窗口中，全部下单请求均是慢请求。",
        "3/6 笔下单均耗时≥180ms",
        "本次监控中3笔下单都大于180毫秒",
    ],
)
def test_affirmative_checkout_claims(statement):
    [claim] = find(statement)["findings"]
    assert claim["kind"] == "all_checkout_slow" and claim["counterexamples"] == 1


@pytest.mark.parametrize(
    "statement",
    [
        "全部慢请求都来自下单",
        "所有下单都很慢",
        "3个慢请求全都是下单",
        "3/7个超180ms请求全部是下单",
        "2/6个超180ms请求全部是下单",
        "约3/6 个超 180ms 请求全部是下单",
        "监控中2笔下单均超过180毫秒",
        "监控显示慢请求主要来自下单",
        "监控中所有慢请求可能是下单",
        "本次监控中，全部慢请求都由下单导致",
        "监控中所有慢请求都来自下单，除了登录",
        "监控中并非所有下单都很慢",
        "监控中所有下单都很慢？",
        "假设监控中所有下单都很慢",
        "“监控中所有下单都很慢”",
        "监控中所有下单都很慢。这个假设已排除。",
        "日志里该Pod所有下单都很慢",
        "监控显示全部成功下单都慢",
        "监控中所有下单都超过200ms",
        "监控中所有下单用户都很慢",
        "监控中所有下单的耗时中位数都超过180ms",
        "监控中所有慢请求都来自下单服务",
        "监控中慢请求是下单",
        "上一小时监控里所有下单都慢",
        1,
        [],
        None,
    ],
)
def test_no_inference_from_partial_ambiguous_or_unscoped_phrases(statement):
    assert find(statement) is None


def test_abstain_without_a_denominator_or_a_valid_measurement():
    assert not find("监控中所有下单都很慢", orders=())
    assert not find("监控中超过180ms的请求均为下单", orders=(100,), others=(180,))
    assert not find(ONLY, confidence="low")
    record, reviewed, matrix = fixture()
    assert not cross.inspect(record, {**reviewed, "state": "abstain"}, matrix)
    assert not cross.inspect({**record, "finish_reason": "length"}, reviewed, matrix)
    assert not cross.inspect({**record, "record_only": True}, reviewed, matrix)
    msg = record["messages"][0]
    assert not cross.inspect({**record, "messages": [msg, *record["messages"]]}, reviewed, matrix)
    msg["content"] = msg["content"].replace("175 秒", "176 秒")
    assert not cross.inspect(record, reviewed, matrix)


def test_incident_schema_and_text_block_use_the_final_report_only():
    record, _, matrix = fixture("")
    body = json.loads(record.pop("result"))
    body["explanation"] = EVERY
    body["unexplained"] = [ONLY]
    record["observed"] = record.pop("before")
    history = record["conversation_history"] = record.pop("messages")
    history[0]["content"] = [{"type": "text", "text": history[0]["content"]}]
    record["analysis"] = history[-1]["content"] = json.dumps(body)
    [item] = cross.inspect(record, review(record), matrix)["findings"]
    assert item["field"] == "explanation"


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"checkout": [1, 0, 2]},
        {"checkout": [1, 0, 2], "other": [2, 0, 1], "extra": 1},
        {"checkout": [True, 0, 2], "other": [2, 0, 1]},
        {"checkout": [1, 0, 2.0], "other": [2, 0, 1]},
        {"checkout": [1, -1, 3], "other": [2, 0, 1]},
        {"checkout": [1, 0], "other": [2, 0, 1]},
        {"checkout": [2, 0, 1], "other": [2, 0, 1]},
        {"checkout": [3, 0, 0], "other": [0, 0, 3]},
        {"checkout": [1, 2, 0], "other": [2, 1, 0]},
    ],
)
def test_companion_shape_counts_and_rank_compatibility(bad):
    record, reviewed, _ = fixture()
    assert not cross.valid(bad, record["before"])
    assert cross.inspect(record, reviewed, bad) is None


def test_monitor_semantics_count_all_checkout_paths_including_rejections_and_no_id_rows():
    rows = [
        {"message": "request complete", "http.req.path": path, "http.resp.status": status, ELAPSED: ms}
        for path, status, ms in [
            ("/cart/checkout", 422, "180.0"),
            ("/cart/checkout", 500, 181),
            ("/cart/checkout", 300, 179.9),
            ("/cart", 500, 180.01),
            ("/", 200, 180),
        ]
    ]
    accepted, *_ = remediate._window(text(rows))
    assert cross.count(accepted) == {"checkout": [1, 1, 1], "other": [0, 1, 1]}


def test_real_monitor_cross_tables_and_rounded_ranks_survive_exhaustive_small_samples():
    for times in product([0, 179.9, 180, 180.1, 999], repeat=3):
        for k in range(4):
            stats, matrix = observation(times[:k], times[k:])
            assert cross.valid(matrix, stats)


@pytest.mark.parametrize(
    "change",
    [
        {"requests": True},
        {"requests": 0},
        {"checkout_attempts": 3.0},
        {"slow_180ms": 4},
        {"invalid_requests": 1},
        {"observation_error": "incomplete"},
        {"share_slow": 0.4},
        {"checkout_p50_ms": float("nan")},
        {"p50_ms": 179},
        {"p99_ms": 220},
    ],
)
def test_inconsistent_stats_are_not_accepted_as_current_monitor_counts(change):
    stats, matrix = observation([100, 250, 300], [50, 70, 200])
    assert not cross.valid(matrix, {**stats, **change})


@pytest.mark.parametrize("value", [True, "180", float("nan"), float("inf"), -1])
def test_do_not_silently_bin_invalid_preprocessed_values(value):
    with pytest.raises(ValueError):
        cross.count([SimpleNamespace(path="/", took_ms=value)])


def test_isolated_fraction_between_affirmative_measurements():
    claim = (
        "解释了多出耗时（中位 243ms 中约 215ms，≈93%）：下单从 ~12ms 变为 ~243ms；"
        "20/482 个超 180ms 请求全部是下单；浏览/购物车/首页不受影响，因为它们不经过这一跳"
    )
    item = find(claim, (100, 250, 300), [50] * 461 + [200] * 18)["findings"][0]
    assert item["field"] == "root_causes.0.explains" and item["counterexamples"] == 18
    assert find(f"{ONLY}；下单耗时从10毫秒升至250毫秒")


@pytest.mark.parametrize(
    "text",
    [
        "下单从10ms升至250ms；3个超180ms请求全部是下单",
        f"假设下单从10ms升至250ms；{ONLY}",
        f"引用；{ONLY}；首页正常",
        f"上次；{ONLY}；首页正常",
        f"“下单从10ms升至250ms；{ONLY}；首页正常”",
        f"{ONLY}；结论有误",
        f"{ONLY}；下单从10ms升至250ms；{EVERY}",
        f"下单从1 0ms升至250ms；{ONLY}",
        f"{ONLY}；仅就第一台前端而言",
        f"{ONLY}；首页正常？",
        f"{ONLY}；首页正常；但有例外",
        "下单从10ms升至250ms；监控中所有慢请求都来自下单",
    ],
)
def test_scope_or_uncertainty_across_count_clauses_abstains(text):
    assert not find(text)
