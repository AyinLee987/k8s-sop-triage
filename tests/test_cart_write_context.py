"""Paired synthetic controls for accidentally rewriting attributed or qualified content."""

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

import pytest
from test_cart_write_qualification import _GROUP, _TAIL, scenario

from triage import cart_write_qualification as qualification
from triage import cart_write_timing

_CONTROLS = {
    "quote": [
        {"cause": _GROUP + "。以上仅为用户原话，并非排查结论"},
        {"cause": _GROUP + "；这只是告警原文。"},
        {"cause": _GROUP + "。以上是引用工单中的初判。"},
        {"pre": "以下 JSON 完整引用了告警报告的原话，并非本次调查的结论。"},
    ],
    "retraction": [
        {"cause": _GROUP + s}
        for s in (
            "；这一说法是错的，实测仅 5ms",
            "；该说法已被证伪",
            "。这一推断已被否定。",
            "。这一结论并非事实。",
        )
    ],
    "restriction": [
        {"cause": _GROUP + s}
        for s in (
            "；但写入操作除外",
            "；此结论只适用于读请求",
            "。上项只涉及 GetCart，写操作未测。",
            "；但实际是 GetCart 慢，其他两个接口耗时正常。",
        )
    ],
    "key": [
        {"other": v}
        for v in (
            {"evidence": [{"AddItem": "完成时间已实测为 315ms"}]},
            {"加购已实测耗时": "315ms"},
            {"evidence": [{"POST /cart": 315}]},
            {"evidence": [{" ＡｄｄＩｔｅｍ ": 315}]},
        )
    ],
    "ambiguous_list": [
        {"cause": _GROUP.replace(a, b)}
        for a, b in (
            ("AddItem 操作", "AddItem等"),
            ("GetCart", "GetCart写入"),
            ("EmptyCart", "EmptyCart读写"),
            ("GetCart", "GetCart等方法"),
        )
    ],
    "format": [
        {"other": {"evidence": [{"A\u200bddItem": "看其他记录"}]}},
        {"other": {"alternatives": ["加\ufeff购不在此范围"]}},
        {"other": {"private": ["ＰＯＳＴ　／ｃａｒｔ"]}},
        {"cause": _GROUP + "；仅供讨论，仍需核实。"},
    ],
    "attributed": [
        {"pre": "下面是转述，不代表本次结论。"},
        {"other": {"evidence": ["上面的判断摘自用户说明"]}},
        {"other": {"alternatives": ["该推断仅为先前假设，已被证伪"]}},
        {"pre": "下面是工单中的原\u200b话。"},
    ],
    "related_disproof": [
        {"other": {"evidence": ["购物车的时间被证 伪"]}},
        {"other": {"alternatives": ["逐次调用增加 200 毫秒已被证伪"]}},
        {"pre": "280–340ms 的说法已被证伪。"},
        {"cause": _GROUP + "；实测已证伪。"},
    ],
    "keep_silent": [
        {"cause": _GROUP + "。上述推论不成立。"},
        {"cause": _GROUP + "。撤回此结论。"},
        {"cause": "“" + _GROUP + "”"},
        {"cause": _GROUP.replace("gRPC", "支付服务")},
    ],
    "eligible": [
        {},
        {"cause": _GROUP},
        {"cause": _GROUP + _TAIL},
        {"cause": _GROUP + "。"},
        {"cause": _GROUP.replace("AddItem 操作", "AddItem 路径")},
        {"other": {"evidence": [{"POST /cart/checkout": "已完成"}]}},
        {"cause": _GROUP + "；仍需核对其他服务的日志"},
        {"cause": _GROUP + "。执行后再查每次调用的持续时间。"},
        {"pre": "支付的延迟推测已被证伪。每次调用另见下文。"},
        {"other": {"evidence": ["早先 500ms 的换汇等待被证伪"]}},
        {"pre": "每次调用待查。另一种网络猜测已被证伪。"},
        {"pre": "每次调用处理如下。\n网络延迟 520ms 已被证伪。"},
    ],
}


def _check(options):
    history, answer = scenario(**options)
    before = deepcopy((history, answer))
    note = cart_write_timing.review(history, answer)
    draft = qualification.preview(history, answer)
    assert (history, answer) == before
    if draft:
        assert note and draft.summary["state"] == "review_only" and draft.content != answer["content"]
        rewritten = {**answer, "content": draft.content}
        assert qualification.preview(history, rewritten) is None
    return Counter(cases=1, questions=int(bool(note)), drafts=int(bool(draft)))


@pytest.mark.parametrize(
    ("kind", "index"), [(k, i) for k, cases in _CONTROLS.items() for i in range(len(cases))]
)
def test_context_can_veto_a_text_edit_without_changing_the_manual_detector(kind, index):
    counts = _check(_CONTROLS[kind][index])
    assert counts["drafts"] == int(kind == "eligible")
    if kind in {"quote", "retraction", "restriction", "key"}:
        assert counts["questions"] == 1


def collect():
    counts = {}
    distinct = set()
    for name, options in _CONTROLS.items():
        total = Counter()
        for control in options:
            key = json.dumps(control, sort_keys=True)
            assert key not in distinct
            distinct.add(key)
            total.update(_check(control))
        counts[name] = total
    return {"version": 1, "cases": len(distinct), "per_group": counts}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
