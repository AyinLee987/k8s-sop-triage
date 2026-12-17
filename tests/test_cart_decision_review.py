"""Private note from a complete synthetic history. No query replay or grade edits."""

import json
from copy import deepcopy

import pytest
from test_cart_decision import page
from test_cart_decision_link import _rows, _step
from test_cart_exclusion_retry import sample
from test_cart_gap_coach import COMPLETE
from test_cart_reply_guards import _raw
from test_cart_service_check import _query

from scripts import trajectory_review
from triage import cart_decision, trajectory, turn_replay
from triage import cart_decision_review as review


def _append(raw, a, b):
    (req,) = a["tool_calls"]
    args = json.loads(req["function"]["arguments"])
    name = req["function"]["name"]
    state, body = turn_replay.visible_body(args, b, name)
    assert state == "verified"
    raw["messages"][-1:-1] = [a, b]
    raw["tool_calls"].append(
        {
            "tool_call_id": req["id"],
            "tool_name": name,
            "result": {"status": "success", "params": args, "data": body.strip()},
        }
    )


def _case(mode=None, *, service="selector"):
    raw = _raw(page([0, 1, 2]))
    (draft,) = cart_decision.preview(raw["messages"][:-1], budget=1).queries
    _append(raw, *_step(draft, 0, _rows(0, mode)))
    if service:
        _append(raw, *_query("shippingservice", service))
    return raw


def _review(raw):
    before = deepcopy(raw)
    result = review.inspect(raw, trajectory.review(raw))
    assert raw == before
    if result:
        text = review.markdown(result) + json.dumps(result)
        for word in (
            "next-",
            "private",
            "synthetic",
            "session",
            "http.req",
            "_id",
            "frontend-",
            "jq_expr",
            "filter",
            "tool_calls",
        ):
            assert word not in text
    return result


def _row(raw):
    (row,) = _review(raw)["decisions"]
    return row


def test_numbering_is_by_archive_without_changing_the_decision_order():
    raw = _case()
    raw["tool_calls"].reverse()
    row = _row(raw)
    assert row == {
        "sources": [{"call": 3, "reason": "completion"}],
        "decision": 2,
        "targets": 3,
        "covered": 1,
        "pending": 2,
        "call": 3,
        "lines": [1],
        "comparison": "matched",
        "reply": 2,
        "logs": {"recovered": 1, "pending": 2, "unresolved": 0, "conflict": 0},
        "groups": [
            {
                "service": "shippingservice",
                "pairs": 1,
                "state": "checked",
                "selector": "different",
                "ports": "matches",
                "selected_app": "paymentservice",
            }
        ],
        "service_comparison": "matched",
        "service_reply": 1,
    }
    text = review.markdown(_review(raw))
    assert "第 2 轮" in text and "选中 paymentservice" in text and "调用 #3" in text and "仍未知" in text


@pytest.mark.parametrize(
    "mode,key", [("conflict", "conflict"), ("duplicate", "conflict"), ("missing", "unresolved")]
)
def test_no_service_attribution_from_an_attempt_without_a_pair(mode, key):
    row = _row(_case(mode))
    assert row["logs"][key] == 1 and "groups" not in row


@pytest.mark.parametrize("step", [0, 1, 2])
@pytest.mark.parametrize("damage", ["body", "params", "status", "alternate"])
def test_archive_can_veto_an_observation_but_cannot_fill_in_missing_values(step, damage):
    raw = _case()
    rec = raw["tool_calls"][step]
    if damage == "body":
        rec["result"]["data"] = "private"
    if damage == "params":
        del rec["result"]["params"]
    if damage == "status":
        rec["result"]["status"] = "no_data"
    if damage == "alternate":
        rec["params"] = {}
    if step == 0:
        assert not _review(raw)
    elif step == 1:
        row = _row(raw)
        assert row["comparison"] == "unverified" and "logs" not in row
    else:
        row = _row(raw)
        assert row["service_comparison"] == "unverified"
        assert row["logs"]["recovered"] == 1
        assert row["groups"] == [{"service": "shippingservice", "pairs": 1, "state": "selected"}]


def test_do_not_cherry_pick_an_exact_query_within_a_parallel_batch():
    raw = _case()
    a, b, c, d, e, f, last = raw["messages"]
    c["tool_calls"].extend(e["tool_calls"])
    raw["messages"] = [a, b, c, f, d, last]
    row = _row(raw)
    assert row["comparison"] == "other" and "logs" not in row


def test_stop_and_another_action_never_become_failed_attempts():
    early = _row(_raw(page([0, 1, 2])))
    assert early["comparison"] == "stop" and "logs" not in early
    later = _row(_case(service=None))
    assert later["service_comparison"] == "stop" and later["groups"][0]["state"] == "selected"
    raw = _case(service=None)
    _append(raw, *_query("cartservice"))
    assert _row(raw)["service_comparison"] == "other"
    other = _review(_raw(page([0, 1, 2]), page([0, 1, 2], include=COMPLETE)))["decisions"]
    assert len(other) == 2 and other[0]["comparison"] == "other" and "logs" not in other[0]


@pytest.mark.parametrize("problem", ["compaction", "id", "alias", "incomplete", "counter"])
def test_no_plan_on_unalignable_history(problem):
    raw = _case()
    if problem == "compaction":
        raw["num_compactions"] = 1
    if problem == "id":
        raw["tool_calls"][1]["tool_call_id"] = "private"
    if problem == "alias":
        raw["conversation_history"] = raw["messages"][:-1]
    if problem == "incomplete":
        raw["messages"].pop()
    if problem == "counter":
        raw["num_llm_calls"] = True
    assert not _review(raw)


def test_limit_too_small_does_not_suggest_automatic_expansion():
    row = _row(_raw(page([0])))
    assert row["covered"] == 0 and row["pending"] == 1 and row["comparison"] == "no_plan"


@pytest.mark.parametrize("mode", ["ping", "only", "mixed"])
def test_opt_in_private_review_preserves_packet_and_default_artifacts(tmp_path, mode):
    raw = _raw(sample()) if mode == "ping" else _case() if mode == "only" else _raw(sample(), sample(limit=2))
    src = tmp_path / "FL01-r1.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    folders = []
    for enabled in (False, True):
        out = tmp_path / str(enabled)
        args = [str(src), "--out", str(out)]
        if enabled:
            args.append("--cart-followup")
        trajectory_review.main(args)
        (packet,) = (out / "packets").iterdir()
        local = out / "local"
        folder = local / packet.stem
        folders.append(folder)
        assert (folder / "cart_decisions.json").exists() == enabled
        assert (local / "cart_decisions.md").exists() == enabled
        assert "cart_decisions" not in packet.read_text(encoding="utf8")
        if enabled:
            assert json.loads((folder / "cart_decisions.json").read_bytes()) == _review(raw)
            assert review.markdown(_review(raw)) in (folder / "review.md").read_text(encoding="utf8")
            if mode != "only":
                text = (local / "cart_retry.md").read_text(encoding="utf8")
                assert "首选方案" in text and "可预览将" not in text
                if mode == "mixed":
                    assert "仅复核" in text
    old, new = folders
    if mode != "only":
        assert (old / "cart_retry.json").read_bytes() == (new / "cart_retry.json").read_bytes()
        assert "可预览将" in (old.parent / "cart_retry.md").read_text(encoding="utf8")
    for root in (old, new):
        path = root.parent.parent / "packets" / (root.name + ".json")
        from triage.reviewer import packet as expected

        assert json.loads(path.read_bytes()) == expected(trajectory.review(raw), root.name)


def test_local_only_flag(tmp_path):
    with pytest.raises(TypeError):
        trajectory_review.prepare(tmp_path, tmp_path / "out", cart_followup=1)
    with pytest.raises(SystemExit):
        trajectory_review.main(
            ["file", "--out", "out", "--cart-followup", "--batch", "in", "--replies", "replies"]
        )
