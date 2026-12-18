"""Privately review recoverability without exposing a request, reply, or target ID."""

import json
from copy import deepcopy
from unittest.mock import patch

import pytest
from test_cart_decision_review import _append
from test_cart_exclusion_retry import close_window
from test_cart_recovery_assist import page
from test_cart_reply_guards import _raw
from test_service_decision import _pair

from scripts import trajectory_review
from triage import cart_preflight_note as note
from triage import trajectory


def _review(raw):
    copy = deepcopy(raw)
    with patch.object(note.cart_recovery_assist, "run", side_effect=AssertionError):
        result = note.inspect(raw, trajectory.review(raw))
    assert raw == copy
    if result:
        text = note.markdown(result) + json.dumps(result)
        for token in (
            "private-",
            "http.req",
            "frontend-",
            "jq_expr",
            "session",
            "tool_call_id",
            "namespace",
            "filter",
            "pod_name",
        ):
            assert token not in text
    return result


@pytest.mark.parametrize("n", [1, 3, 6])
@pytest.mark.parametrize("closed", [False, True])
def test_note_distinguishes_a_log_draft_from_a_ready_check(n, closed):
    source = page(range(n))
    raw = _raw(close_window(*source) if closed else source)
    result = _review(raw)
    (row,) = result["decisions"]
    text = note.markdown(result)
    assert row["decision"] == 2 and row["targets"] == n and row["proposed"] == n // 3
    assert row["state"] == ("idle" if n < 3 else "ready" if closed else "window")
    assert row["selected"] == (n // 3 if closed else 0)
    assert row["pending"] == n - row["selected"]
    assert ("if_selected" in row) == ("EndpointSlice" in text) == bool(row["selected"])
    assert ("固定时间窗" in text) == (row["state"] == "window")


def _with_service(later=False):
    raw = _raw(close_window(*page(range(3))))
    _append(raw, *_pair("service", service="cartservice"))
    if not later:
        a, b, x, y, end = raw["messages"]
        raw["messages"] = [x, y, a, b, end]
    return raw


@pytest.mark.parametrize("later", [True, False])
def test_conditional_cost_requires_earlier_evidence(later):
    raw = _with_service(later)
    raw["tool_calls"].reverse()
    result = _review(raw)
    (row,) = result["decisions"]
    assert row["call"] == 2 and row["lines"] == [1] and row["decision"] == (2 if later else 3)
    r = row["if_selected"]["cartservice"]
    assert r["additional_reads"] == 1 + int(later) and r["if_new_window_blocked"] == int(not later)
    assert ("重复查询受限" in note.markdown(result)) == (not later)


@pytest.mark.parametrize("later", [True, False])
def test_cannot_borrow_an_unconfirmed_service_page(later):
    raw = _with_service(later)
    raw["tool_calls"][1]["result"]["data"] += "changed"
    result = _review(raw)
    assert result["decisions"][0]["state"] == ("ready" if later else "unverified")
    assert ("if_selected" in result["decisions"][0]) == later


@pytest.mark.parametrize("damage", ["result", "id", "compact", "pending"])
def test_no_positive_preview_from_broken_log_history(damage):
    raw = _raw(close_window(*page(range(3))))
    if damage == "result":
        raw["tool_calls"][0]["result"]["data"] += "changed"
    if damage == "id":
        raw["tool_calls"][0]["tool_call_id"] = "wrong"
    if damage == "compact":
        raw["num_compactions"] = 1
    if damage == "pending":
        raw["messages"][0]["tool_calls"][0]["pending_approval"] = True
    assert not _review(raw)


def test_opt_in_local_only(tmp_path):
    raw = _with_service()
    src = tmp_path / "incident.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    for enabled in (True, False):
        out = tmp_path / str(enabled)
        summary = trajectory_review.prepare(src, out, cart_followup=enabled)
        (packet,) = (out / "packets").iterdir()
        folder = out / "local" / packet.stem
        file = folder / "cart_preflight.json"
        index = folder.parent / "cart_preflight.md"
        assert ("cart_preflight_notes" in summary) == file.exists() == index.exists() == enabled
        assert json.loads(packet.read_bytes()) == trajectory_review.packet(trajectory.review(raw), packet.stem)
        if enabled:
            data = json.loads(file.read_bytes())
            assert data == _review(raw)
            for target in (folder / "review.md", index):
                assert note.markdown(data).strip() in target.read_text(encoding="utf8")
