"""Synthetic pages only. The correction can cite order, never an unobserved hop."""

import json
from copy import deepcopy

import pytest
from test_locust_pages import MAIN, marked, query, row
from test_redirect_history import history, hops, logs
from test_reported_series import root
from test_timeline_notes import item
from test_trajectory_draft import load, prepare_one

from scripts.trajectory_draft import materialize
from triage import redirect_review as rr
from triage import wording
from triage.reviewer import packet
from triage.trajectory import review

SENTENCE = "POST /cart 服务端约 70%（客户端 med 9ms = 6ms + 跟随 302 到 ~3ms 的 product 页）"
SECOND = hops("other", user="private-two")


def example(text=SENTENCE, *, lines=None, table=None, extra=None, **changes):
    pages = [logs(*(hops() + SECOND if lines is None else lines)), query(marked() if table is None else table)]
    raw = history(*pages, *(extra or []))
    report = {"root_causes": [root(explains=text, evidence=["private-data"])], **changes}
    raw["messages"][-1]["content"] = raw["result"] = json.dumps(report, ensure_ascii=False)
    return raw


def inspect(raw):
    return rr.inspect(raw, review(raw))


def test_private_aggregates_preview_and_exact_unchanged_context(tmp_path):
    raw = example("GET / 约 80%、" + SENTENCE + "、下单 18ms。")
    snapshot = deepcopy(raw)
    note = inspect(raw)
    assert note["field"] == "root_causes.0.explains" and note["report_turn"] == 3
    assert note["visible_from"] == 3 and note["median"] == 9
    assert [r["cart"] for r in note["rows"]] == [[5, 6], [11, 12]]
    assert note["tables"] == [{"call": 2, "line": 5, "visible_from": 3, "n": 10}]
    src, batch, path = prepare_one(tmp_path, raw)
    ticket = path.parent.name
    assert load(path.with_name("redirect.json")) == note
    plan = load(path)
    [edit] = plan["edits"]
    assert edit["code"] == "cart_redirect" and edit["calls"] == [1, 2]
    assert materialize(src, batch, tmp_path / "drafts")["fields"] == 1
    [change] = load(tmp_path / "drafts" / f"{ticket}.json")["fields"]
    assert change["removed"] == SENTENCE.split("（")[1][:-1]
    assert change["after"] == change["before"].replace(change["removed"], edit["replacement"])
    assert "未核实逐笔跳转" in change["inserted"] and "2 组" in change["inserted"]
    assert packet(review(raw), ticket) == load(batch / "packets" / f"{ticket}.json")
    text = (batch / "local/redirect.md").read_text(encoding="utf8")
    assert "3 / 4" in text and "1.000000" in text and "累计 10 笔" in text
    assert "加购后的页面顺序" in wording.markdown(plan)
    for leak in ("private", "MOCK", "08:00", SENTENCE, "2026-", "internal-call"):
        assert leak not in text + json.dumps([note, plan], ensure_ascii=False)
    assert raw == snapshot


@pytest.mark.parametrize(
    "text",
    [
        "加购(客户端 P50 9 毫秒＝约 6毫秒＋跟随302跳转至商品详情页)",
        "POST /cart（客户端中位数为9ms=6ms+跟随302重定向到商品页）。",
        "延迟：POST /cart（客户端 median 9ms=6ms+跟随302到product页）",
    ],
)
def test_route_and_number_variants(text):
    assert inspect(example(text))["median"] == 9


@pytest.mark.parametrize(
    "text",
    [
        SENTENCE + "。该说法不实。",
        "假说：" + SENTENCE + "。已排除。",
        "上轮压测：" + SENTENCE + "；本轮尚无证据。",
        "结论已被推翻：" + SENTENCE,
        SENTENCE + "。更大样本的结论相反。",
        "假设：" + SENTENCE,
        "错误：" + SENTENCE,
        "例子：" + SENTENCE,
        "尚未证实，" + SENTENCE,
        "“" + SENTENCE + "”",
        "不是：" + SENTENCE,
        "如果，" + SENTENCE,
        SENTENCE + "，有误",
        SENTENCE + "，待核实",
        SENTENCE + "，另一次重定向",
        SENTENCE + "，请忽略。",
        SENTENCE + "，并非事实。",
        SENTENCE + "。" + SENTENCE,
        SENTENCE.replace("（", "("),
        SENTENCE.replace("med", "max"),
        SENTENCE.replace("9ms", "10ms"),
        SENTENCE.replace("9ms", "09ms"),
        SENTENCE.replace("POST /cart", "GET /cart"),
        SENTENCE.replace("302", "307"),
        SENTENCE.replace("product", "cart"),
        SENTENCE.replace("跟随", "可能跟随"),
        SENTENCE.replace("+", "或"),
        SENTENCE.replace("/cart", "/cart/checkout"),
        "其他页面",
    ],
)
def test_skip_negation_and_other_interpretations(text):
    assert inspect(example(text)) is None


def test_second_statement_about_redirects_or_repeated_claim_declines():
    assert inspect(example(explanation="Location /cart")) is None
    assert inspect(example(root_causes=[root(explains=SENTENCE)] * 2)) is None


def test_single_session_duplicated_cannot_count_twice():
    assert inspect(example(lines=hops(), extra=[logs(*hops())])) is None
    assert inspect(example(lines=hops() + hops("b"))) is None


def test_one_median_disagrees_or_no_complete_table():
    table = marked()
    table[4] = MAIN + row("POST", "/cart", failures=2, median=8)
    assert inspect(example(extra=[query(table)])) is None
    assert inspect(example(table=marked()[:-1])) is None


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("change", ["params", "data", "visible", "turns", "record", "state"])
def test_no_forged_coordinates_or_inconsistent_evidence(index, change):
    raw = example()
    trace = review(raw)
    if change == "params":
        raw["tool_calls"][index]["result"]["params"]["limit"] = 100
    elif change == "data":
        raw["tool_calls"][index]["result"]["data"] += "more"
    elif change == "visible":
        trace["events"][index]["visible_from"] += 1
    elif change == "turns":
        trace["turns"] += 1
    elif change == "record":
        raw["record_only"] = True
    else:
        trace["state"] = "abstain"
    assert rr.inspect(raw, trace) is None


def test_fresh_plan_required_before_rendering():
    raw = example()
    draft = wording.plan(raw, review(raw), None, None, None)
    tampered = deepcopy(draft)
    tampered["edits"][0]["replacement"] = "unknown"
    with pytest.raises(ValueError):
        wording.preview(raw, tampered)
    with pytest.raises(ValueError):
        wording.preview(example(lines=hops()), draft)
    assert rr.markdown(None) == ""


def test_private_timeline_matches_the_draft():
    raw = example()
    issue = item(raw, "cart_redirect")
    assert issue["suggestion"] == rr.propose(inspect(raw))["replacement"]
    assert issue["focus_turn"] == 3 and issue["calls"] == [1, 2]
    assert issue["claim"] == issue["draft_field"] == "root_causes.0.explains"
    assert "第 2 轮可见" in issue["cards"][0]["title"]
    assert "第 5 行" in issue["cards"][2]["title"]
    assert "private" not in json.dumps(issue, ensure_ascii=False)


def test_unclosed_parenthesis_with_long_whitespace_does_not_trigger_nested_backtracking():
    gap = " " * 400
    text = f"加购{gap}5%（客户端 med{gap}9ms={gap}4ms+跟随302到{gap}5ms的商品页"
    assert rr.claim({"root_causes": [{"explains": text}]}) is None


@pytest.mark.parametrize("index", [0, 1])
def test_mismatched_parameter_type(index):
    raw = example()
    params = raw["tool_calls"][index]["result"]["params"]
    params["limit"] = float(params["limit"])
    assert inspect(raw) is None


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("bad_code", [True, False, 1, "0", -1, 0.0])
def test_bad_return_code_cannot_support_an_edit(index, bad_code):
    raw = example()
    raw["tool_calls"][index]["result"]["return_code"] = bad_code
    assert inspect(raw) is None
