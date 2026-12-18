"""No private record, model, API or tool needed."""

import json
from argparse import Namespace
from io import BytesIO, TextIOWrapper

import pytest
from test_decision_drift import _requests
from test_log_filter_guard import CONFLICT
from test_tool_followup_log import example

from scripts import decision_drift as cli


def _pipe(monkeypatch, data):
    stream = TextIOWrapper(BytesIO(json.dumps(data).encode()))
    monkeypatch.setattr(cli.sys, "stdin", stream)


def test_command_preserves_order_without_printing_the_user_input(monkeypatch, capsys):
    data = {"messages": [_requests(("do-not-export", CONFLICT))], "compacted": False}
    for opts in ([], ["--json"]):
        _pipe(monkeypatch, data)
        cli.main(["--stdin", "--verify", *opts])
        text = capsys.readouterr().out
        assert "do-not-export" not in text and "private" not in text
        if opts:
            report = json.loads(text)
            assert report["checked_prefixes"] is True
            assert report["records"][0]["first"][0]["issued"] == 1
        else:
            assert "第 1 轮 发出 #1" in text and "都会被排除" in text


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"messages": []},
        {"messages": [], "compacted": 0},
        {"messages": [], "compacted": False, "grade": "private"},
        {"messages": [{"role": "assistant", "content": "private"}], "compacted": True},
    ],
)
def test_command_refuses_unverified_input_without_partial_output(bad, monkeypatch, capsys):
    _pipe(monkeypatch, bad)
    with pytest.raises(SystemExit) as err:
        cli.main(["--stdin"])
    assert err.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "private" not in output.err


def test_count_actions_separately_from_investigations(monkeypatch):
    def inputs(args):
        yield "one", [_requests(("a", CONFLICT), ("b", CONFLICT))]
        yield "two", example()["messages"]

    monkeypatch.setattr(cli.dispatch_review, "_inputs", inputs)
    result = cli.collect(Namespace(stdin=False, verify=True))
    assert result["summary"] == {
        "runs": 2,
        "turns": 4,
        "calls": 4,
        "with_tool_error": 1,
        "with_preview": 1,
        "with_conflict": 1,
        "conflict_without_tool_error": 1,
        "tool_error_without_conflict": 1,
        "events": {"empty_by_construction": 2},
        "errors": 1,
        "followup": {"full": 1},
    }
    text = cli.render(result)
    # One investigation has two parallel contradictions. The other has an
    # earlier syntax failure even though its later receipt shows a recovery.
    assert [e["issued"] for e in result["records"][0]["first_issue"]] == [1, 2]
    assert [e["issued"] for e in result["records"][1]["first_issue"]] == [1]
    assert not result["records"][1]["first"]
    left, right = text.split("## two")
    assert left.count("**首次**") == 2 and right.count("**首次**") == 1
    assert "无法按 JSON 解析" in right and "补回" in right
    assert "显示 1/1 行" in right and "仅核实可见行" in right


def test_limit_and_alias_notes_belong_to_their_specific_pages():
    logs = cli._observed(
        {
            "state": "full",
            "pages": [
                {"issued": 3, "shown": 40, "available": 42, "multiple_containers": False},
                {"issued": 5, "shown": 40, "available": 61, "multiple_containers": True},
            ],
        }
    )
    assert "#3 显示 40/42 行" in logs and "#5 多容器合计显示 40/61 行" in logs
    endpoints = cli._observed(
        {
            "state": "partial",
            "pages": [{"issued": 3, "ready_label": False}, {"issued": 5, "ready_label": True}],
        }
    )
    assert "仅补回部分字段" in endpoints and "#3" not in endpoints and "#5 的 ready 别名" in endpoints
