"""Synthetic counterexamples. No labels, references or archived messages."""

import json
from dataclasses import replace

import pytest
from test_log_funnel import POD, page
from test_log_stages import page as empty

from scripts import window_count_preview as p


def example(kind="filled", cid="c1"):
    name = p.source.LOG
    service = "adservice" if kind == "filled" else "emailservice"
    pod = f"{service}-ab0123456-abc12"
    if kind == "filled":
        args, body = page(total=134, matched=60, excluded=7, available=40, limit=2)
        args["pod_name"] = pod
        body = body.replace(POD, pod)
        text = "adservice 最近1分钟共134行日志。"
    else:
        args, body = empty(
            total=73, matched=73, filter=None, exclude_filter=None, pod_name=pod
        )
        text = "emailservice 近 1 分钟内 73 条日志。"
    params = json.dumps(args)
    meta = json.dumps({"tool_name": name, "tool_call_id": cid})
    content = (
        f"Params used for the tool call: {params}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={meta}{body}"
    )
    call = {"id": cid, "function": {"name": name, "arguments": params}}
    return [
        {"role": "assistant", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": cid, "name": name, "content": content},
    ], text


@pytest.mark.parametrize(("kind", "limit"), [("filled", 121), ("empty", 0)])
def test_locates_one_page(kind, limit):
    messages, text = example(kind)
    result = p.preview(messages, text + "\n" + text)
    assert [len(x) for x in result.values()] == [1, 1, 1]
    ((pg, ref),) = result["C"].items()
    assert pg.high == limit and pg.clock > 0 and pg.visible == 2 and pg.sent == 1
    assert text[ref.left : ref.right].startswith("1")
    assert str(pg.total) in text[ref.left : ref.right]


@pytest.mark.parametrize(
    "text",
    [
        "adservice 最近2分钟共134行日志。",
        "adservice 最近1分钟共121行日志。",
        "adservice 最近1分钟共120行日志。",
        "adservice、emailservice 最近1分钟共134行日志。",
        "adservice 最近1分钟共134行日志？",
        "并非 adservice 最近1分钟共134行日志。",
        "adservice 最近1分钟约134行日志。",
        "adservice 最近1分钟至少134行日志。",
        "adservice 最近1分钟至多134行日志。",
        "adservice 最近1分钟共134行日志左右。",
        "adservice 最近1分钟筛前134行日志，展示2行。",
        "adservice 最近1分钟共134条请求。",
        "adservice 最近1分钟共134行日志。\n更正，看错了。",
        "“adservice 最近1分钟共134行日志”，此句不成立。",
        "旧稿称 adservice 最近1分钟共134行日志，实际应撤回。",
        "adservice-123456789-fffff 最近1分钟共134行日志。",
        "adservice 最近1分钟共134行日志，合并多次查询。",
        "adservice 01:05 最近1分钟共134行日志。",
    ],
)
def test_wording_guards(text):
    assert not p.preview(example()[0], text)["C"]


@pytest.mark.parametrize(
    "change",
    ["partial", "echo", "missing", "wrong_id", "repeat", "multi", "shape", "status"],
)
def test_malformed_or_incomparable(change):
    original, text = example()
    other, _ = example(cid="c2")
    output = other[1]["content"]
    if change == "partial":
        other[1]["content"] = output[:-41]
    elif change == "echo":
        other[1]["content"] = output.replace('"limit": 2', '"limit": 3', 1)
    elif change == "missing":
        other.pop()
    elif change == "wrong_id":
        other[1]["content"] = output.replace('"c2"', '"cx"')
    elif change == "multi":
        other[1]["content"] = output.replace(
            "Total logs found", "- Container(s): Multiple containers\nTotal logs found"
        )
    elif change == "shape":
        other[1]["content"] = output.replace("53.0%", "23.0%").replace("44.8%", "67.3%")
    elif change == "status":
        other[1]["status"] = "error"
    assert not p.preview(original + other, text)["C"]


@pytest.mark.parametrize(
    "modify",
    [
        {"pod": "adservice-12345678-qwert"},
        {"multiple": True},
        {"total": 155, "removed": 2},
        {"total": 134, "removed": 1, "clock": 8},
    ],
)
def test_competing_pages(modify):
    history, text = example()
    (pg,) = p.pages(history)[0]
    (claim,) = p.claims(text)
    other = replace(pg, index=2, **modify)
    assert not p.bind(claim, [pg, other], set())
    assert not p.bind(claim, [other, pg], set())


def test_json_coordinates_and_object_boundary():
    history, text = example()
    assert not p.preview(
        history,
        '{"object":"adservice","why":"正常"}, {"object":"other","why":"1分钟共134行日志"}',
    )["C"]
    msg = '  "not_causes": [{"object":"adservice","why":"1分钟共134行日志"}]'
    (ref,) = p.preview(history, msg)["C"].values()
    assert msg[ref.left : ref.right] == "1分钟共134行"
    assert not p.preview(history[:-1], text)["C"]


def test_preserve_independent_wording_result():
    from scripts import window_count_replay as audit

    rows = list(audit.wording())
    assert len(rows) == 24
    assert [i for i, y, _ in rows if y] == [1, 5, 8, 11, 14, 17, 20, 23]
    assert [i for i, _, z in rows if z] == [22]
    assert audit.summary() == {"A": (363, 24, 5), "B": (18, 11, 5), "C": (4, 3, 4)}
