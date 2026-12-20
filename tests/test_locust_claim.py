"""Only point to original coordinates of independently verified Locust summary rows."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _raw
from test_locust_denominators import snapshot
from test_locust_pages import MAIN, POD, query

from scripts.trajectory_review import prepare
from triage import locust_claim, locust_review, trajectory

TOTAL = "Locust 累计：2349 请求、9 失败(0.38%)、整体中位 10ms。"
TICKS = chr(96) * 3


def source(*pages, statement=TOTAL):
    raw = _raw(*[query(rows) for rows in (pages or [snapshot(2349, 9)])])
    for t in raw["tool_calls"]:
        t["result"]["data"] = "\n" + t["result"]["data"]
    report = json.dumps({"root_causes": [{"object": "frontend", "cause": "slow"}]})
    raw["result"] = raw["messages"][-1]["content"] = (
        "\nprivate heading\n" + statement + "\n" + TICKS + "json\n" + report + "\n" + TICKS
    )
    return raw


def inspect(raw):
    t = trajectory.review(raw)
    tables = locust_review.inspect(raw, t)
    before = deepcopy((raw, t, tables))
    note = locust_claim.references(raw, t, tables)
    assert before == (raw, t, tables)
    text = locust_claim.markdown(note) + json.dumps(note)
    assert all(s not in text for s in ("private", "2349", "0.38", POD, "tool_call_id", "timestamp"))
    return note


def test_same_rate_does_not_select_a_different_denominator_or_partial_row():
    rows = snapshot(2349, 9)[-1:] + snapshot(2343, 9) + [MAIN] + snapshot(2349, 9) + snapshot(2345, 9)
    note = inspect(source(rows))
    assert note == {
        "turn": 2,
        "report_line": 3,
        "locations": [{"issued": 1, "returned": 1, "archive": 1, "line": 38, "visible_from": 2}],
    }
    assert inspect(source(rows, statement=TOTAL.replace("2349", "2345")))["locations"][0]["line"] == 56
    assert not inspect(source(rows, statement=TOTAL.replace("2349", "2344")))


def test_repeated_totals_keep_all_positions_even_with_parallel_reordering():
    first, other = snapshot(2349, 9), snapshot(2343, 9)
    raw = source(first, other, first)
    a, fa, b, fb, c, fc, end = raw["messages"]
    a["tool_calls"].extend([*b["tool_calls"], *c["tool_calls"]])
    raw["messages"] = [a, fb, fc, fa, end]
    raw["tool_calls"].reverse()
    note = inspect(raw)
    assert note["turn"] == 2
    assert sorted((r["issued"], r["returned"], r["archive"]) for r in note["locations"]) == [
        (1, 3, 3),
        (3, 2, 1),
    ]


@pytest.mark.parametrize(
    "statement",
    [
        TOTAL.replace("9 失败", "8 失败"),
        TOTAL.replace("0.38", "0.39"),
        TOTAL.replace("2349", "444"),
        TOTAL.replace("累计", "本次告警"),
        TOTAL.replace("请求、", "请求、\n"),
        TOTAL.replace("0.38%", "0.38%）"),
        TOTAL.replace("0.38%", "0.38% / 0%"),
        TOTAL.replace("Locust", ""),
        TOTAL.replace("2349 请求、", ""),
        "这只是示例。\n" + TOTAL,
        "上次的报告引用如下。\n" + TOTAL,
        TOTAL + "\n撤回以上结论。",
        TOTAL + "\n" + TOTAL,
        "GET /cart | " + TOTAL,
        "占全部请求 9/2349 ≈ 0.38%；对下单延迟贡献 0%。",
    ],
)
def test_no_reference_to_an_unsupported_or_different_claim(statement):
    assert not inspect(source(statement=statement))


@pytest.mark.parametrize(
    "damage",
    ["archive", "params", "counter", "compressed", "grade", "other", "body", "answer", "signature", "result"],
)
def test_no_material_for_wrong_or_missing_archive(damage):
    raw = source()
    message = raw["messages"][-1]
    call = raw["tool_calls"][0]
    if damage == "archive":
        call["result"]["data"] += " "
    elif damage == "params":
        del call["result"]["params"]
    elif damage == "counter":
        raw["num_llm_calls"] = 1
    elif damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "grade":
        raw[next(iter(locust_claim.grading_feedback.FIELDS))] = True
    elif damage == "other":
        call["tool_call_id"] = "unknown"
    elif damage == "body":
        raw["messages"][1]["content"] += "?"
    elif damage == "answer":
        message["content"] += "other"
    elif damage == "signature":
        message["provider_specific_fields"] = {"signature": "private"}
    elif damage == "result":
        raw["result"] += "other"
    assert not inspect(raw)


def test_only_privately_rendered_context_changes(tmp_path):
    raw = source()
    loc = locust_claim.markdown(inspect(raw))
    src = tmp_path / "incident.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    out = tmp_path / "batch"
    prepare(src, out)
    local = out / "local"
    (ticket,) = json.loads((local / "index.json").read_bytes())
    for path in (local / ticket / "review.md", local / "locust.md"):
        body = path.read_text(encoding="utf8")
        assert body.count(loc.strip()) == 1 and "完整答复第 3 行" in body and "归档 #1 第 18 行" in body
    for path in (local / "overview.md", local / "summary.json", out / "packets" / f"{ticket}.json"):
        assert "对照报告中的压测累计数" not in path.read_text(encoding="utf8")
    note = json.loads((local / ticket / "locust.json").read_bytes())
    assert note == locust_review.inspect(raw, trajectory.review(raw))
    assert json.loads(src.read_bytes()) == raw
