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
    data = json.loads(_demo(tmp_path, "--json"))
    assert data["action_scope"]["turns"] == 1 and data["action_scope"]["actions"] == 2
    record = data["records"][0]
    assert [e["issued"] for e in record["first_action"]] == [1, 2]
    assert record["gaps"][0]["prior"] == [1]
    assert record["gaps"][0]["issued"] == 3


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
