"""Keep cart retry decisions private, tied to exactly one verified reply and reviewed gap."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion import example
from test_cart_exclusion_retry import sample
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_rejection import CART, PRIVATE, _pair
from test_log_funnel import POD
from test_visible_failures import CODE, REQ

from scripts import trajectory_review
from triage import cart_exclusion_review as review
from triage import cart_rpc_review, trajectory
from triage.reviewer import packet


def view(raw):
    snapshot = deepcopy(raw)
    result = review.inspect(raw, trajectory.review(raw))
    assert raw == snapshot
    return result


def test_exact_verified_page_with_minimal_counts_only():
    raw = _raw(sample())
    result = view(raw)
    assert result == {
        "version": 1,
        "pages": [
            {
                "call": 1,
                "turn": 1,
                "visible_from": 2,
                "matched": 3,
                "other_get_errors": {},
                "retry": {
                    "action": "preview",
                    "reason": "word_boundary",
                    "unpaired": 1,
                    "shown": 1,
                    "available": 1,
                    "excluded": 2,
                    "upper": 3,
                    "limit": 3,
                },
            }
        ],
    }
    text = review.markdown(result)
    for fragment in ("第 2 轮起可见", r"\bping\b", "1 + 2 = 3", "重新采集", "未补发", "无法凭行数"):
        assert fragment in text
    for secret in (POD, "private", PRIVATE, "PiNg", "health", "request complete", "synthetic-", "2026-01"):
        assert secret not in text + json.dumps(result)


@pytest.mark.parametrize(
    "changes,fragment",
    [
        ({"include": "request complete"}, "包含"),
        ({"limit": 2}, "挤掉"),
        ({"limit": None}, "挤掉"),
        ({"closed": False}, "起止"),
        ({"exclude": "ping|desc"}, "排除式"),
    ],
)
def test_reason_but_no_edit_when_guard_fails(changes, fragment):
    result = view(_raw(sample(**changes)))
    text = review.markdown(result)
    assert "仅复核" in text and fragment in text and r"\bping\b" not in text
    assert "None" not in text


def test_existing_error_and_other_routes_do_not_substitute_for_a_cart_pair():
    error, done = _pair(CART)
    spare = {**error, REQ: "spare", "http.req.path": "/"}
    raw = _raw(example(done, error, spare))
    note = view(raw)
    assert note["pages"][0]["other_get_errors"] == {"home": 1}
    text = review.markdown(note)
    assert "首页 1 笔" in text and "顺序" in text and "商品详情" not in text


@pytest.mark.parametrize(
    "variant", ["add_turn", "coordinate", "invalid", "abstain", "archive", "name", "reply", "status"]
)
def test_no_note_after_chronology_or_record_damage(variant):
    raw = _raw(sample())
    if variant == "invalid":
        raw["messages"][-1]["content"] = raw["result"] = "invalid"
    if variant == "archive":
        raw["tool_calls"][0]["result"]["data"] = "corrupt"
    if variant == "name":
        raw["messages"][1].pop("name")
    if variant == "reply":
        raw["messages"][1]["content"] = "bad"
    if variant == "status":
        raw["messages"][1]["status"] = "error"
    trace = trajectory.review(raw)
    if variant == "coordinate":
        trace["events"][0]["visible_from"] = 3
    if variant == "add_turn":
        trace["turns"] += 1
    if variant == "abstain":
        trace["state"] = "abstain"
    assert review.inspect(raw, trace) is None


def test_partial_cross_page_conflict_vetoes_the_whole_plan():
    page = sample(available=2, limit=4)
    first = json.loads(page[1].splitlines()[0])
    raw = _raw(page, _page({**first, CODE: 200}))
    still_visible = cart_rpc_review.inspect(raw, trajectory.review(raw))
    assert still_visible["pages"][0]["groups"][0]["count"] == 1
    assert view(raw) is None


@pytest.mark.parametrize("parallel", [True, False])
def test_reversed_archive_and_parallel_history_never_mix_actions(parallel):
    raw = _raw(sample(), sample(limit=2))
    raw["tool_calls"].reverse()
    if parallel:
        first, a, second, b, final = raw["messages"]
        first["tool_calls"].extend(second["tool_calls"])
        raw["messages"] = [first, b, a, final]
    pages = view(raw)["pages"]
    assert {r["call"]: (r["visible_from"], r["retry"]["action"]) for r in pages} == {
        2: (2, "preview"),
        1: (2 if parallel else 3, "review"),
    }


@pytest.mark.parametrize(
    "changes,has_note",
    [({}, True), ({"limit": 2}, True), ({"removed": 0}, False), ({"exclude": "health"}, False)],
)
def test_prepare_keeps_packet_and_review_protocol_unchanged(tmp_path, changes, has_note):
    src = tmp_path / "FL02-r1.json"
    raw = _raw(sample(**changes))
    src.write_text(json.dumps(raw), encoding="utf8")
    batch = tmp_path / "blind"
    summary = trajectory_review.prepare(src, batch)
    (path,) = (batch / "packets").iterdir()
    assert json.loads(path.read_bytes()) == packet(trajectory.review(raw), path.stem)
    assert "cart_retry" not in path.read_text(encoding="utf8")
    private = batch / "local"
    index = private / "cart_retry.md"
    folder = private / path.stem
    data = folder / "cart_retry.json"
    assert summary.get("cart_retry_notes") == (1 if has_note else None)
    assert index.exists() == data.exists() == has_note
    if has_note:
        assert json.loads(data.read_bytes()) == view(raw)
        text = index.read_text(encoding="utf8")
        assert f"({path.stem}/review.md)" in text
        assert review.markdown(view(raw)) in (folder / "review.md").read_text(encoding="utf8")
        assert PRIVATE not in text and "不能加总" in text
