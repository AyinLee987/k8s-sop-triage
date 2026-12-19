"""Run the shareable demo from outside the checkout, with only the standard library."""

import json
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_EXAMPLE = _ROOT / "examples/drift-table.json"


def _demo(tmp_path, *args, data=None):
    body = _EXAMPLE.read_bytes() if data is None else json.dumps(data).encode()
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            "-S",
            str(_ROOT / "scripts/decision_drift.py"),
            "--stdin",
            "--verify",
            *args,
        ],
        input=body,
        capture_output=True,
        check=True,
        cwd=tmp_path,
        timeout=30,
    )
    assert not result.stderr
    assert list(tmp_path.iterdir()) == []
    text = result.stdout.decode("utf8")
    for private in ("request-a", "request-b", "request-c", ".metadata.name", "boutique", "Resource="):
        assert private not in text
    return text


def test_shared_example_without_saved_investigations(tmp_path):
    draft = _demo(tmp_path, "--through-turn", "1")
    assert "最早在第 1 轮发现 2 个问题动作" in draft
    assert "1 次表格请求共 2 列无法解析" in draft and "1 次字段选择器缺少运算符" in draft
    assert draft.count("已看到 0 次匹配") == 2
    assert draft.count("**首次**") == 2
    assert "第 1 轮 发出 #1" in draft and "第 1 轮 发出 #2" in draft
    assert "第 2 列" in draft and "第 3 列" in draft and "field_selector" in draft
    assert "第 2 轮" not in draft
    assert "少查" not in draft and "返回的报错" not in draft
    full = _demo(tmp_path)
    assert full.count("已看到 1 次匹配") == 2
    assert full.count("**首次**") == 2 and "**后续**" not in full
    assert "#1 返回的报错指向第 2 列" in full and "#2 返回的报错指向 field_selector" in full
    assert "#3 相比 #1 少查了字段" in full
    assert "第 2 列（Service 端口号）、第 3 列（选择器的 app 值）" in full
    data = json.loads(_demo(tmp_path, "--json"))
    assert data["action_scope"]["turns"] == 1 and data["action_scope"]["actions"] == 2
    record = data["records"][0]
    assert [e["issued"] for e in record["first_action"]] == [1, 2]
    assert record["gaps"][0]["prior"] == [1]
    assert record["gaps"][0]["issued"] == 3
    assert record["column_losses"][0]["columns"] == [2, 3]


def test_clearing_only_one_problem_leaves_the_other_at_its_original_location(tmp_path):
    example = json.loads(_EXAMPLE.read_bytes())
    example["messages"] = example["messages"][:2]
    a, b = example["messages"][1]["tool_calls"]

    def replace(call, **edits):
        fn = call["function"]
        fn["arguments"] = json.dumps(json.loads(fn["arguments"]) | edits)

    replace(a, columns="NAME:.metadata.name,PORT:.spec.ports[*].port,APP:.spec.selector.app")
    row = json.loads(_demo(tmp_path, "--json", data=example))["records"][0]
    assert [e["issued"] for e in row["first_action"]] == [2]
    replace(b, field_selector="metadata.name=example")
    row = json.loads(_demo(tmp_path, "--json", data=example))["records"][0]
    assert not row["first_issue"] and "first_action" not in row
    assert "selector_checks" not in row and "column_checks" not in row


def test_pinned_time_comparison_needs_no_live_cluster_or_private_cohort(tmp_path):
    data = json.loads((_ROOT / "examples/drift-window.json").read_text(encoding="utf-8"))
    assert "Remove the filter" in data["messages"][2]["content"]
    first = [json.loads(data["messages"][i]["tool_calls"][0]["function"]["arguments"]) for i in (1, 3)]
    assert {k for k in first[0] if first[0][k] != first[1][k]} == {"start_time", "end_time"}
    for turn in (1, 2, 3):
        text = _demo(tmp_path, "--compare-windows", "--through-turn", str(turn), data=data)
        assert text.count("**工具时间范围**") == 1 and "第 1 轮 #1" in text
        assert "500 至 830 毫秒" in text and "只检查第 0 毫秒" in text
        assert ("第 2 轮 #2 仅扩时间范围" in text) == (turn >= 2)
        assert ("时间筛选后为 0 行" in text) == (turn >= 2)
        assert ("第 3 轮看到 3 行" in text) == (turn == 3)
        assert not any(x in text for x in ["**首次**", "synthetic", "Remove the filter", "2025-01-01"])
    assert "工具时间范围" not in _demo(tmp_path, data=data)


def test_terminal_evidence_demo_keeps_time_repair_separate_from_the_count(tmp_path):
    data = json.loads((_ROOT / "examples/drift-evidence.json").read_bytes())

    def trace(*args):
        result = json.loads(_demo(tmp_path, "--json", "--trace-evidence", *args, data=data))
        row = result["records"][0]
        assert row["first_with_time"][0]["issued"] == 1
        return row["evidence_trace"]

    assert trace("--through-turn", "3") == []
    (item,) = trace()
    assert item["submitted"] == 4 and item["kind"] == "check_shipper_count"
    assert item["time_context"] == [
        {"turn": 1, "issued": 1, "visible_from": 2, "first_rows": [2], "first_visible": 3, "linked": [3]}
    ]
    assert [(p["issued"], p["without"]) for p in item["pages"]] == [(2, "other_overlap"), (3, "absent")]
    assert item["without_cited"] == "absent" and item["only_cited"] == "same"
    answer = data["messages"][-1]
    answer["content"] = answer["content"].replace("1 次 collector busy", "2 次 collector busy")
    assert trace() == []


def test_four_drafts_from_one_author_without_results(tmp_path):
    data = json.loads((_ROOT / "examples/drift-window-batch.json").read_text(encoding="utf-8"))
    fixture = json.loads((_ROOT / "tests/fixtures/dispatch_clock_drafts.json").read_text(encoding="utf-8"))
    drafts = data["messages"][-1]["tool_calls"]
    assert [json.loads(req["function"]["arguments"]) for req in drafts] == fixture[0]
    result = _demo(tmp_path, "--compare-windows", data=data)
    assert "1 次完全错开，1 次只覆盖部分时段" in result
    assert "#1 请求该秒第 500 至 830 毫秒" in result and "#3 整秒版与请求有交集" in result
    assert "少了末尾 350 毫秒" in result and "起点提前了 550 毫秒" in result
    assert not any(s in result for s in ("#2", "#4", "看到", "次为空页", "**首次**", "2026-", "-blue"))
    assert "整秒版" not in _demo(tmp_path, data=data)


def test_silent_wrong_label_is_already_visible_without_either_page(tmp_path):
    from scripts import drift_metadata_controls as control

    data = json.loads((_ROOT / "examples/drift-metadata.json").read_bytes())
    messages = data["messages"]
    table, query = (json.loads(messages[i]["content"].splitlines()[-1]) for i in (2, 4))
    assert table["stderr"] is None and table["rows"] == ["edge-a   <none>", "edge-b   <none>"]
    assert json.loads(messages[3]["tool_calls"][0]["function"]["arguments"]) == control._request()
    assert control._jq_values(query) == {"edge-a": None, "edge-b": "internal"}
    for limit in (1, 2, 3):
        args = ["--through-turn", str(limit)]
        result = json.loads(_demo(tmp_path, "--json", *args, data=data))
        assert result["summary"]["turns"] == limit and result["summary"]["errors"] == 0
        row = result["records"][0]
        assert (
            row["metadata_checks"]
            == row["first_action"]
            == [
                {
                    "kind": "metadata_path",
                    "turn": 1,
                    "issued": 1,
                    "prior": [],
                    "metadata": [{"column": 2, "map": "labels"}],
                }
            ]
        )
    text = _demo(tmp_path, data={"compacted": False, "messages": messages[:2]})
    assert "第 1 轮 发出 #1" in text and "第 2 列的标签键" in text
    assert "kubernetes_jq_query" in text and "保留对象名" in text and "整行筛选" in text
    assert not any(s in text for s in ("edge-a", "edge-b", "internal", "service-name", "<none>"))
    # With the correct second request as the first and only draft there is nothing to warn about.
    clean = {"compacted": False, "messages": [messages[0], messages[3]]}
    assert "first_action" not in json.loads(_demo(tmp_path, "--json", data=clean))["records"][0]
