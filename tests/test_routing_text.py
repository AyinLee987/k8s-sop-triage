"""R320. Artificial handoffs and notes, without using labels or stored reports."""

import json

import pytest

from scripts import harness_session as h
from scripts import routing_text as r


def report(body):
    fence = chr(96) * 3
    decision = json.dumps({"root_causes": ["推荐端主因是网络。"]}, ensure_ascii=False)
    return "\r\n".join([body, fence + "json", decision, fence, ""])


def test_original_line_numbers_and_punctuation_survive_decision_removal():
    notes = ["\n  第一条进度。 调查中；\r\n  ", "  ", "\n\n第三条！"]
    text = report("\r\n  \r\n  第一点？  第二点。 \r\n\r\n第三点; 2.5 ms, OK! ")
    parts = r.segments(text, notes)
    assert parts == [
        (1, 2, "第一条进度。"),
        (1, 2, "调查中；"),
        (3, 3, "第三条！"),
        (0, 3, "第一点？"),
        (0, 3, "第二点。"),
        (0, 5, "第三点; 2.5 ms, OK!"),
    ]
    assert r.cheap(parts) == r.cheap([])


@pytest.mark.parametrize(
    "text", ["无清单", report("正文") + "补充", report("正文")[:-4]]
)
def test_invalid_final_decision_cannot_leak_into_the_text(text):
    with pytest.raises(ValueError):
        r.segments(text, [])


def test_four_controls_use_their_own_earliest_segment():
    notes = ["先查网络。推荐端有异常。"]
    body = (
        "应用等待尚未核实。推荐端可能是网络或线程池阻塞。\n"
        "推荐服务不支持网络，更倾向应用等待；RecommendationService 首查传输层。"
        "推荐服务主因是网络。"
    )
    parts = r.segments(report(body), notes)
    assert r.cheap(parts) == {
        "app": {"service": 2, "term": 3, "both": 4, "stance": 5},
        "network": {"service": 2, "term": 1, "both": 4, "stance": 6},
    }


@pytest.mark.parametrize(
    "text",
    [
        "推荐服务不倾向网络。",
        "推荐端先查网络？",
        "推荐入口的网络和应用层都可能是主因。",
        "推荐服务可能由网络导致。",
        "推荐端根因候选为网络或进程内阻塞。",
        "推荐端优先查网络还是线程池排队。",
        "推荐服务存在网络抖动。",
        "推荐服务根因未定，网络延迟 20ms。",
        "REC: network is not the root cause.",
    ],
)
def test_mentions_do_not_imply_a_choice(text):
    match = r.cheap([(0, 1, text)])
    assert match["network"]["both"] == 1
    assert not any(hit["stance"] for hit in match.values())


@pytest.mark.parametrize(
    ("text", "direction"),
    [
        ("推荐更可能是应用层延迟。", "app"),
        ("推荐服务优先核查工作线程排队。", "app"),
        ("REC 首选应用。", "app"),
        ("推荐服务端优先查网络延迟。", "network"),
        ("recommendation-service 倾向于入站延迟。", "network"),
        ("首查推荐端的丢包。", "network"),
        ("RecommendationService: most likely network.", "network"),
    ],
)
def test_explicit_priority_in_both_languages(text, direction):
    match = r.cheap([(0, 9, text)])
    assert set(match[direction].values()) == {1}
    assert sum(hit["stance"] for hit in match.values()) == 1


def test_path_alone_no_choice_and_unrelated_term_no_service():
    match = r.cheap([(0, 1, "推荐链路上有慢请求，先查推荐服务。")])
    assert all(hit["service"] == 1 and hit["term"] == 0 for hit in match.values())
    match = r.cheap([(0, 1, "记录 RECENT 和 recorder，推荐先查网络。")])
    assert match["network"] == {"service": 0, "term": 1, "both": 0, "stance": 0}


def test_contrast_does_not_attribute_a_negated_cause():
    match = r.cheap([(0, 1, "推荐端并非网络问题，而是工作线程阻塞。")])
    assert match["network"]["stance"] == 0 and match["app"]["stance"] == 1


def test_rules_can_be_frozen_and_return_no_mutable_regex_state():
    rules = r.rules()
    digest = h.digest(rules)
    assert rules == json.loads(json.dumps(rules))
    rules["terms"]["network"] = "other"
    assert h.digest(r.rules()) == digest != h.digest(rules)
