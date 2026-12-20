"""Keep hindsight separate from original decisions, grades, packets and other investigations."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_coach_experiment import _plain
from test_coach_log_receipts import _parts
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, REQUIRED, query
from test_endpoint_retry import BOTH, FINAL, PORTS
from test_query_comparison import ITERATE
from test_review_queue_cli import _files
from test_table_columns import _REPAIRED, _service, _table
from test_tool_followup_endpoint import _DATA, _DUAL
from test_tool_followup_receipts import _case, _damage
from test_tool_localization_query import _raw

from scripts import review_queue as queue
from scripts import trajectory_review
from triage import tool_outcome


def _notes(*raw):
    before = deepcopy(raw)
    rows = [
        {"source": f"FL{i:02d}-r1.json", "ticket": str(i) * 32, **queue.local_entry(r)}
        for i, r in enumerate(raw, 1)
    ]
    plan = queue.build(rows)
    frozen = deepcopy(plan)
    text = queue.markdown(plan)
    assert raw == before and plan == frozen
    for token in ("private", "boutique", ".items", "tool_call", "jq_expr", "shippingservice", "8080"):
        assert token not in text + json.dumps(plan, ensure_ascii=False)
    return [h for row in rows for h in row["hints"]], text


def test_later_changes_never_reach_the_first_decision():
    first, second = _case("table"), _case("table")
    _damage(second, 2, "result.tool_call_id")
    (a, b), text = _notes(first, second)
    assert a.pop("after")["links"][0]["reply"] == "nonempty"
    assert b.pop("after")["links"][0]["reply"] == "unverified"
    assert a == b
    assert "2 条关联到 2 次不同的后续请求" in text and "2 次参数与修正稿一致" in text
    assert text.count("事后对照　调用 2 ") == 2
    assert "回包未核实" in text and text.count("表格按修正列返回数据") == 1


def test_distinct_targets_for_one_later_reply_keep_their_own_descriptions():
    raw = _raw([query(IP, err=BAD_IP), query(REQUIRED, err=ITERATE)], [query(_DUAL, _DATA)])
    hints, text = _notes(raw)
    assert len(hints) == 2 and "2 条关联到 1 次不同的后续请求" in text
    assert text.count("事后对照　调用 3 ") == 1
    assert "对应原调用 1，有地址" in text and "对应原调用 2，有端口" in text


def test_never_join_two_partial_results():
    raw = _raw([query(BOTH, err=BAD_IP)], [query(ADDRESS, OK), query(FINAL, PORTS)])
    hints, text = _notes(raw)
    assert len(hints) == 1 and "1 条关联到 2 次不同的后续请求" in text
    assert "有地址，本页未核实原始端口对象" in text
    assert "有原始端口对象，本页未核实地址" in text
    assert "有地址和端口" not in text and "有地址和原始端口对象" not in text


def test_same_target_recurrence_and_changed_projection_are_not_exact_retries():
    raw = _raw([_service()], [_service(pattern="private-pattern")], [_table("services", _REPAIRED, count=0)])
    (a, b), text = _notes(raw)
    assert "同类报错　调用 2 与此前已见的 1 同类，参数有变，资源范围相同" in text
    assert a["after"]["links"][0]["reply"] == "empty" and "返回空结果" in text
    assert not b["after"]["links"] and "调用 2，未找到符合条件的后续对照" in text


def test_no_link_for_a_hidden_earlier_diagnostic_or_unverified_receipt():
    raw = _plain()
    _parts(raw)["result"]["role"] = "private-conflict"
    hints, text = _notes(raw)
    assert len(hints) == 3 and "after" not in hints[-1]
    assert "2 条已核实提示" in text and "调用 1，未找到符合条件" in text
    assert "对应原调用 2，" in text and "对应原调用 3，" not in text


@pytest.mark.parametrize("mismatch", ["turn", "visible_from", "code", "issued", "call"])
def test_inconsistent_or_unavailable_join_never_means_nothing_happened(mismatch, monkeypatch):
    raw = _case("logs")
    data = tool_outcome.review(raw)
    data["rows"][0][mismatch] = "private-conflict"
    monkeypatch.setattr(tool_outcome, "review", lambda r: data)
    (h,), text = _notes(raw)
    assert h["after"] == {"evidence_state": "unavailable", "links": []}
    assert "跳过后续对照" in text and "未找到符合条件" not in text and "事后对照暂不可用" in text


def test_combining_options_only_changes_the_two_local_queue_files(tmp_path, monkeypatch):
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(_case("table")), encoding="utf8")
    monkeypatch.setattr(trajectory_review.uuid, "uuid4", lambda: SimpleNamespace(hex="0" * 32))
    a, b = tmp_path / "before", tmp_path / "after"
    for directory, on in [(a, False), (b, True)]:
        trajectory_review.prepare(path, directory, tool_checks=True, query_arguments=True, review_queue=on)
    actual = _files(b)
    note = actual.pop("local/queue.md").decode("utf8")
    assert "事后对照　调用 2 " in note
    after = json.loads(actual.pop("local/queue.json"))["rows"][0]["hints"][0]["after"]
    assert after["links"][0]["reply"] == "nonempty"
    assert actual == _files(a)
