"""A failed inference from a product list is a reason to check the path, not to assign a new cause."""

import copy
import json

import pytest
from test_catalog_scope import POD, inspect, record
from test_recommendation_match import A, B, C, _list, _page, _triplet

from scripts.trajectory_review import prepare
from triage import catalog_scope, timeline_notes
from triage import recommendation_match as match
from triage.trajectory import review

FRONT = "frontend-72679-vxl99"
PREMISE = "只看见两条单 id 的记录，所以商品页基本不调 recommendation"
FENCE = chr(96) * 3


def other(name, order):
    rows = _triplet(name, A)
    for row in rows:
        row["http.req.path"] = "/cart/checkout" if order else "/cart"
        row["http.req.method"] = "POST" if order else "GET"
    rows[1].pop("id")
    rows[1]["message"] = "order placed" if order else "view user cart"
    return rows


def make(phrase=PREMISE):
    data = record("尚待核实")
    messages = data["messages"]
    start = messages[3]["content"].index("=" * 80)
    footer = messages[3]["content"][start:]
    items = (C, "D" * 10, "E" * 10, "F" * 10, "G" * 10)
    logs = [_list("1735689600." + suffix, *items) for suffix in ("000", "001", "0011", "0012", "002", "003")]
    messages[3]["content"] = "\n".join([*logs, footer])
    rows = [*_triplet("first", A), *_triplet("second", B), *other("browse", False), *other("buy", True)]
    add, received = copy.deepcopy(messages[2:4])
    req = add["tool_calls"][0]
    req["id"] = received["tool_call_id"] = "new"
    req["function"]["arguments"] = req["function"]["arguments"].replace(POD, FRONT)
    received["content"] = _page(rows) + "\n" + footer.replace(POD, FRONT)
    messages[-1:-1] = [add, received]
    data["tool_calls"].append(
        {"tool_call_id": "new", "tool_name": "fetch_pod_logs", "result": {"status": "success"}}
    )
    data["result"] = messages[-1]["content"] = f"说明\n{phrase}\n{FENCE}json\n{data['result']}\n{FENCE}"
    return data


def test_attach_only_aggregates_and_preserve_original_and_blind_review(tmp_path):
    raw = make()
    raw["tool_calls"].reverse()
    before = copy.deepcopy(raw)
    note = inspect(raw)
    assert note["kind"] == "product_route"
    assert note["context_from"] == note["claim_turn"] == 4
    assert note["line"] == 2 and note["review_related"] == "not_causes.0"
    assert note["image_table"] == {"call": 3, "visible_from": 2}
    assert note["frontend"]["call"] == 1 and note["recommendation"]["call"] == 2
    assert note["views"][0]["complete_assignments"] == 12
    assert note["joint"][0] == {"cart": 1, "order": 1, "complete_assignments": 24}
    assert all(v["interior"] == 0 for v in note["views"][1:])
    issue = timeline_notes._catalog(note)
    assert issue["calls"] == [3, 1, 2]
    assert issue["matching"][0]["joint_ways"] == "24"
    assert issue["matching"][0]["product_ways"] == "12"
    assert issue["focus_turn"] == 4
    assert issue["action"] == "check"
    assert "真实" not in issue["suggestion"] and "product_ids" in issue["suggestion"]
    src, root = tmp_path / "trace.json", tmp_path / "review"
    src.write_text(json.dumps(raw))
    assert prepare(src, root)["catalog_notes"] == 1
    (packet,) = (root / "packets").iterdir()
    assert json.loads(packet.read_bytes())["trace"] == review(raw)
    folder = root / "local" / packet.stem
    assert json.loads((folder / "catalog.json").read_bytes()) == note
    assert json.loads((folder / "candidate.json").read_bytes())["suggested_answer"] is None
    rendered = catalog_scope.markdown(note)
    assert "联合完整配法" in rendered and "第 2 行" in rendered
    for secret in (POD, FRONT, A, B, C, "first", "shared", "1735689600", "2025-01-01"):
        assert secret not in rendered + json.dumps([note, issue], ensure_ascii=False)
    assert raw == before


@pytest.mark.parametrize(
    "phrase",
    [
        "可能" + PREMISE,
        "如果" + PREMISE,
        "不能认为" + PREMISE,
        PREMISE + "？",
        PREMISE + "\n" + PREMISE,
        PREMISE + "，这个想法需要修正",
        "只有很少单 ID 的日志，商品页基本不调推荐服务",
        "没有查到日志，所以商品页不调用推荐服务",
        "单 id 是输入，所以主页几乎不调 recommendation",
    ],
)
def test_do_not_attribute_uncertain_or_different_premise(phrase):
    assert inspect(make(phrase)) is None


@pytest.mark.parametrize(
    "position,old,new", [(1, FRONT, FRONT + "x"), (3, POD, POD + "x"), (1, "v0.10.3", "latest")]
)
def test_pod_and_image_must_match(position, old, new):
    raw = make()
    msg = raw["messages"][position]
    msg["content"] = msg["content"].replace(old, new)
    assert inspect(raw) is None


def test_hidden_unlinked_or_different_report_cannot_create_a_trace_fact():
    raw = make()
    raw["messages"][5]["content"] = "unparseable"
    assert inspect(raw) is None
    raw = make()
    raw["messages"][-1]["content"] = "撤回"
    assert inspect(raw) is None
    raw = make()
    raw["messages"][3]["tool_call_id"] = "missing"
    assert inspect(raw) is None


def test_combined_hypothesis_competes_for_rows_and_order_needs_catalog_response():
    front = [(0, 1, 2, A), (0, 1, 2, B), (0, 1, 2, "view user cart"), (0, 1, 2, "order placed")]
    items = (A, B, C)
    rows = [(0, items), (1, ()), (1, (C,)), (2, (C,)), (3, items)]
    assert match.counterexample(front, rows)["joint"][0]["complete_assignments"] == 0
    rows.insert(-1, (2, (B, C)))
    assert match.counterexample(front, rows)["joint"][0]["complete_assignments"] == 0
    rows.insert(-1, (2, items))
    result = match.counterexample(front, rows)
    assert result["joint"][0]["complete_assignments"] == 18
    assert result["views"][0]["complete_assignments"] == 9


def test_primary_evidence_does_not_use_metadata_from_an_unreleased_page():
    raw = make()
    trace = review(raw)
    trace["events"][1]["visible_from"] = trace["turns"] + 1
    assert catalog_scope.inspect(raw, trace) is None
