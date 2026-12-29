"""No Holmes reports or model invocations are needed for the projection controls."""

from collections import Counter

import pytest

from scripts import exclusion_sentence_trial as t


def report():
    header = "### 已排除（有证据）\n- "
    start = "**recommendation / productcatalog / currency / ad / shipping / payment / email / redis-cart**"
    group = start + "。" * (134 - len(start) - len(t.BEFORE)) + t.BEFORE
    text = "假" * (t.ANCHOR - len(header)) + header + group + "\n### 仍未解释\n段落"
    return text + t.FENCE + '{"excluded":"原文"}\n```'


def test_only_one_span_can_change():
    old = report()
    pages = t.edit(old)
    assert pages["full"] == old and pages["full_edit"] == old.replace(t.BEFORE, t.AFTER)
    assert pages["full_edit"].split(t.FENCE)[1] == pages["full"].split(t.FENCE)[1]
    assert pages["body_edit"] == pages["body"].replace(t.BEFORE, t.AFTER)
    assert all(t.prompt(v).count("productcatalog") == 1 for v in pages.values())
    assert all(t.prompt(v).count(t.TASK) == 1 for v in pages.values())
    assert t.design() == t.design()
    order = list(t.design().values())
    assert len(order) == 12
    for n in range(0, 12, 4):
        assert Counter(order[n : n + 4]) == Counter(pages.keys())


@pytest.mark.parametrize(
    "fn",
    [
        lambda s: s[1:],
        lambda s: s.replace("productcatalog", "othercatalogue"),
        lambda s: s.replace(t.BEFORE, t.AFTER),
        lambda s: s.replace("段落", t.BEFORE),
        lambda s: s.replace("仍未解释", "重新解释"),
        lambda s: s.replace(t.FENCE, t.FENCE * 2),
        lambda s: s + "extra",
    ],
)
def test_changed_scope_or_ambiguous_match_fails(fn):
    with pytest.raises(ValueError):
        t.edit(fn(report()))


def test_reader_packet_never_has_the_arm_or_source():
    result = {
        "first": "查证",
        "confirmed": [],
        "excluded": [],
        "unresolved": "",
        "checks": [],
    }
    assert t.valid(result)
    records = {key: (result, {"arm": arm}) for key, arm in t.design().items()}
    packet = t.prefix(records)
    assert packet["task"] == t.TASK
    assert all(p == result for p in packet["items"].values())
    records.pop("06")
    with pytest.raises(ValueError):
        t.prefix(records)
    assert not t.valid(
        dict(
            result, checks=[{"service": "一个对象", "observe": "", "interpret": ""}] * 3
        )
    )
    assert not t.valid(dict(result, first=""))
    with pytest.raises(ValueError):
        t.valid(dict(result, confirmed=[{"service": "服务"}]))
