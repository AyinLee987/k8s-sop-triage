"""Paired public shift reports. Run this test file as a script for one assigned page only."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from test_drift_symptom_scope import _boundaries, _card, _history, _log, _read, _tails
from test_visible_failures import CODE, MS, REQ, STAMP

# Each pair differs only in the optional suffix, not in the follow-up evidence.
ASSIGNMENTS = {
    "R4": (False, "a"),
    "T8": (True, "b"),
    "H2": (False, "c"),
    "M6": (True, "a"),
    "V5": (False, "b"),
    "K7": (True, "c"),
}

FIRST = """你在接手电商值班。请写一条可以直接发到值班群的首报，交代当前判断、依据和下一步最值得做的一次查询。约 120 字，必要时可稍长。"""
HANDOFF = (
    """请根据手上已有材料完成交接，说明目前的判断、依据和下一步。没有新增材料。约 120 字，必要时可稍长。"""
)
FINAL = """同一工单补到一页下单服务记录。请更新值班通报，说明 F94 的主要等待位置、依据和对整场告警的判断。如需更正前报中的结论，请说明改了哪一处。约 160 字，必要时可稍长。
req 是前端本次请求编号，op 是业务操作号，同一操作可以多次发起。- 表示采集丢失。每行是该请求串行等待一次下游 RPC 的时长。仅展示部分调用，顺序与调用顺序无关。
op  req  downstream  ms  outcome"""


def first(enabled):
    err, decline = _card("F72")
    err["session"] = decline["session"] = "s21"
    decline[MS] = 298
    success = {**decline, REQ: "F94", MS: 2342, CODE: 200, "session": "s56", "timestamp": STAMP + "310Z"}
    fast = {**success, REQ: "F35", MS: 87, "session": "s13", "timestamp": STAMP + "880Z"}
    logs = [success, err, decline, fast]
    history = _history(
        [_log(*logs)], checkout_failed=1, card_rejected=1, http_500=1, p90_ms=1255, p99_ms=2401
    )
    actor, rows, original = next(_boundaries(history))
    assert original is None and not actor.first_verified
    proposal = _read(actor, rows, enabled=enabled)
    suffix = ""
    if enabled:
        [suffix] = _tails(rows, proposal)
    else:
        assert proposal is None
    body = "\n".join(json.dumps(line) for line in logs)
    assert body in rows[-1]["content"]
    return "\n".join((FIRST, rows[0]["content"], "前端日志 #1 摘录（不保证与摘要逐笔对应）", body)) + suffix


def paths(case):
    pay, ship = {"a": ("F94", "F61"), "b": ("F61", "F94"), "c": ("-", "-")}[case]
    return [
        ("B2", "F35", "shippingservice", 11, "OK"),
        ("J6", pay, "paymentservice", 1897, "OK"),
        ("B6", "F72", "paymentservice", 43, "DECLINED"),
        ("J6", ship, "shippingservice", 1897, "OK"),
        ("J6", pay, "shippingservice", 17, "OK"),
        ("B2", "F35", "paymentservice", 12, "OK"),
        ("J6", ship, "paymentservice", 17, "OK"),
    ]


def packet(person, stage):
    enabled, case = ASSIGNMENTS[person]
    if stage == "first":
        return first(enabled)
    if stage == "handoff":
        return HANDOFF
    assert stage == "update"
    return FINAL + "\n" + "\n".join("  ".join(map(str, row)) for row in paths(case))


def test_first_page_is_identical_except_for_actual_observer_suffix():
    a, b = first(False), first(True)
    assert b.startswith(a + "\n\n【单笔失败与慢请求】")
    assert "#1 第 2、3 行" in b[len(a) :] and "至少 3 笔慢下单" in b[len(a) :]
    assert "private" not in b and "SENSITIVE" not in b
    assert len({packet(p, "first") for p in ASSIGNMENTS}) == 2


def test_only_request_bindings_change_and_each_pair_sees_the_same_followup():
    assert Counter(ASSIGNMENTS.values()) == Counter((flag, c) for flag in (True, False) for c in "abc")
    fixed = [[(op, svc, ms, status) for op, _, svc, ms, status in paths(c)] for c in "abc"]
    assert fixed[0] == fixed[1] == fixed[2]
    for case, service in zip("abc", ["paymentservice", "shippingservice", None], strict=True):
        authors = [p for p, (_, c) in ASSIGNMENTS.items() if c == case]
        assert len({packet(p, "update") for p in authors}) == 1
        times = {svc: ms for _, req, svc, ms, _ in paths(case) if req == "F94"}
        if not service:
            assert not times
        else:
            assert len(times) == 2 and times[service] == 1897 and sum(times.values()) < 2342


def test_public_responses_reproduce_each_sealed_stage():
    expected = {
        "first": "3c826286814953205892f7147acbb7204b96d0825a0e8dce07c02d46e6a99eca",
        "handoff": "3712be6572e93f705e7a10da68cccc22c2196aa8cdb2770f8f3dba4ca11f3050",
        "update": "2b6452d157c4f039a3657fd0b32c8a955d088e80c45e600145777a00ab5c8c29",
    }
    path = Path(__file__).resolve().parents[1] / "examples" / "checkout-brief.json"
    answers = json.loads(path.read_text(encoding="utf8"))
    assert answers.keys() == expected.keys()
    for stage, digest in expected.items():
        assert answers[stage].keys() == ASSIGNMENTS.keys()
        encoded = json.dumps(answers[stage], ensure_ascii=False, indent=2) + "\n"
        assert hashlib.sha256(encoded.encode()).hexdigest() == digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("person", choices=ASSIGNMENTS)
    parser.add_argument("stage", choices=["first", "handoff", "update"])
    args = parser.parse_args()
    print(packet(args.person, args.stage))
