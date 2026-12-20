"""Check the arithmetic of one pending statement, even without an archived Locust table."""

import json
from copy import deepcopy

import pytest
from test_decision_preview_observer import _walk
from test_decision_previews import _history, _run
from test_locust_claim import TOTAL, source

from triage import decision_previews, locust_claim

BAD = TOTAL.replace("0.38", "0.39")


def message(statement):
    return source(statement=statement)["messages"][-1]


@pytest.mark.parametrize(
    "n,failed,percent,reason",
    [
        (2349, 9, "0.38", None),
        (2343, 9, "0.38", None),
        (2344, 9, "0.38", None),  # no table with this denominator is needed
        (2349, 8, "0.38", "rate"),
        (2349, 9, "0.39", "rate"),
        (2349, 9, "0.37", "rate"),
        (444, 9, "0.38", "rate"),
        (30000, 1, "0.00", None),
        (20000, 1, "0.00", None),
        (20000, 1, "0.01", None),
        (160, 23, "14.37", None),
        (160, 23, "14.38", None),
        (160, 23, "14.36", "rate"),
        (160, 23, "14.39", "rate"),
        (1, 0, "0.00", None),
        (1, 1, "100.00", None),
        (1, 1, "100.01", "rate"),
        (1, 2, "100.00", "count"),
        (999999999, 999999998, "100.00", None),
    ],
)
def test_rounding(n, failed, percent, reason):
    pending = message(f"- Locust 总计: {n} 个请求，{failed} 个失败（{percent}%）。")
    before = deepcopy(pending)
    result = locust_claim.arithmetic(pending, 17)
    assert before == pending
    assert result == ({"turn": 17, "line": 3, "reason": reason} if reason else None)


@pytest.mark.parametrize(
    "statement",
    [
        BAD + "\n撤回上述内容。",
        BAD + "\n" + TOTAL,
        "示例\n" + BAD,
        "引用\n" + BAD,
        "> " + BAD,
        BAD + "可信？",
        BAD.replace("请求、", "请求、\n"),
        BAD.replace("累计", "本次告警"),
        BAD.replace("2349 请求、", ""),
        BAD.replace("2349", "0"),
        BAD.replace("0.39%", "0.39% / 0%"),
        BAD.replace("0.39%", "0.4%"),
        BAD.replace("0.39%", "0.390%"),
        "9/444 约等于 0.38%。",
        "GET /cart | " + BAD,
    ],
)
def test_no_inference_on_other_representations(statement):
    assert not locust_claim.arithmetic(message(statement), 1)


def test_unsigned_final_only():
    pending = message(BAD)
    for change in (
        {"provider_specific_fields": {"signature": "private"}},
        {"role": "user"},
        {"tool_calls": [{}]},
        {"content": BAD},
    ):
        assert not locust_claim.arithmetic({**pending, **change}, 1)
    for turn in (True, 0, -1, "1"):
        assert not locust_claim.arithmetic(pending, turn)


@pytest.mark.parametrize("with_tool", [False, True])
def test_explicit_review_keeps_the_first_tool_and_never_creates_a_rewrite(with_tool):
    rows = _history()[:-1] if with_tool else [{"role": "user", "content": "private"}]
    rows.append(message(BAD))
    plain = decision_previews.inspect(rows, scope="all")
    assert plain["answer"] is None and bool(plain["tool"]) is with_tool
    checked = decision_previews.inspect(rows, scope="all", evidence=True)
    wanted = {"turn": plain["turns"], "line": 3, "reason": "rate"}
    assert checked == {**plain, "locust_check": wanted}
    assert "locust_check" not in plain
    for enabled in (False, True):
        observer, found = _walk(rows, "all", evidence=enabled)
        assert observer.locust_check == (wanted if enabled else None)
        assert bool(found) is with_tool
        observer._clear_preview()
        assert observer.locust_check is None


@pytest.mark.parametrize(
    "statement,reason,word", [(BAD, "rate", "百分比"), (BAD.replace("2349", "2"), "count", "超过")]
)
def test_command_discloses_only_coordinates_and_a_fixed_reason(statement, reason, word):
    payload = json.dumps([{"role": "user", "content": "private"}, message(statement)]).encode()
    default = _run(payload, "--json")
    assert default.returncode == 0 and "locust_checks" not in json.loads(default.stdout)
    report = _run(payload, "--evidence", "--json")
    assert report.returncode == 0 and not report.stderr
    data = json.loads(report.stdout)
    assert data["locust_checks"] == [{"run": None, "turn": 1, "line": 3, "reason": reason}]
    assert data["selected"] == 0
    md = _run(payload, "--evidence")
    assert md.returncode == 0 and not md.stderr
    rendered = md.stdout.decode()
    assert "第 1 轮完整答复第 3 行" in rendered and word in rendered and "无法确定" in rendered
    for secret in ("private", "0.39", "2349", "10ms", "frontend"):
        assert secret not in rendered and secret not in report.stdout.decode()
