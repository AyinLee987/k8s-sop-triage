"""Synthetic timelines only. Check when observations became visible and how their contexts overlap."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_guards import base as slices
from test_endpoint_overlap_review import _exchange, sequence
from test_service_projection_guards import base as service
from test_trajectory_cost import fixture, result

from scripts import service_followup as review
from scripts import trajectory_cost
from triage import service_milestones


def _measured(raw):
    stats = fixture([result(size=20)])
    for key in ("messages", "tool_calls"):
        del stats[key]
    raw.update(stats)
    for m in raw["messages"]:
        m["token_count"] = 9 if m["role"] == "tool" else 5
    raw["metadata"]["tokens"]["tools_tokens"] = 9 * len(raw["tool_calls"])
    raw["num_llm_calls"] = sum(m["role"] == "assistant" for m in raw["messages"])
    return raw


def _check(raw):
    before = deepcopy(raw)
    view = review.audit(raw)
    assert raw == before
    for private in (
        "private",
        "192.0.2.",
        "fixture-member",
        "kubernetes.io",
        "tool_call_id",
        "spec.",
        "targetRef",
    ):
        assert private not in json.dumps(view, allow_nan=False)
    return view


@pytest.mark.parametrize("order", ["prior", "same_decision", "later"])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "peer,status", [(None, "not_observed"), ("paymentservice", "same_app"), ("cartservice", "other_app")]
)
def test_pair_timing_and_peer_observation_are_independent(order, reverse, peer, status):
    raw = _measured(sequence(order, peer=peer))
    if reverse:
        raw["tool_calls"].reverse()
    view = _check(raw)
    first = view["first"]
    assert first["selector"]["visible_from"] == (4 if order == "later" else 3)
    assert first["shared"]["visible_from"] == (4 if order == "prior" else 3)
    assert first["aligned"]["visible_from"] == (3 if order == "same_decision" else 4)
    [item] = first["aligned"]["items"]
    assert item["peer_selector"] == status
    assert item["slice_calls"] == ([1] if reverse else [3])
    assert item["service_calls"] == [2] and item["peer_calls"] == ([2] if peer else [])
    assert first["aligned"]["followup"]["requests"] == 0
    assert first["selector"]["followup"]["requests"] == int(order == "prior")
    assert first["shared"]["followup"]["requests"] == int(order == "later")


def test_late_reply_is_valid_timing_evidence_but_cannot_use_next_turn_token_math():
    raw = _measured(sequence("while_pending"))
    first = service_milestones.inspect(raw)["first"]
    assert first["selector"]["visible_from"] == 4
    assert first["shared"]["visible_from"] == first["aligned"]["visible_from"] == 5
    with pytest.raises(ValueError):
        review.audit(raw)


@pytest.mark.parametrize(
    "defect", ["api", "service_label", "missing_address", "bad_echo", "not_ready", "expected", "other_pair"]
)
def test_missing_or_expected_same_page_witness_cannot_link_the_selector(defect):
    raw = sequence()
    params, data = slices()
    if defect == "api":
        data["scope"]["api_version"] = "v1"
    if defect == "service_label":
        data["scope"]["label_selector"] = params["label_selector"] = (
            "kubernetes.io/service-name=shippingservice"
        )
    if defect == "missing_address":
        data["results"][0]["endpoints"][0]["addr"] = []
    if defect == "not_ready":
        data["results"][0]["endpoints"][0]["ready"] = False
    if defect == "expected":
        data["results"][0]["svc"] = "frontend-external"
        data["results"][1]["svc"] = "frontend"
    if defect == "other_pair":
        data["results"][1]["svc"] = "cartservice"
    q, m, c = _exchange(params, data, "slice-query")
    raw["messages"][-3:-1] = [q, m]
    if defect == "bad_echo":
        c["result"]["data"] = "{}"
    raw["tool_calls"][-1] = c
    view = _check(_measured(raw))
    assert view["expected_shared_pairs"] == int(defect == "expected")
    assert ("shared" in view["first"]) == (defect == "other_pair")
    assert "aligned" not in view["first"] and "selector" in view["first"]


@pytest.mark.parametrize("same_turn", [True, False])
@pytest.mark.parametrize("changed", [True, False])
def test_one_batch_one_cutoff_preserves_all_ties_and_blocks_conflicting_observations(same_turn, changed):
    raw = sequence("same_decision")
    params, data = service()
    if not changed:
        data["results"][0]["selector"]["app"] = "shippingservice"
    q, m, c = _exchange(params, data, "private-second")
    raw["tool_calls"].append(c)
    if same_turn:
        raw["messages"][2]["tool_calls"].extend(q["tool_calls"])
        raw["messages"].insert(3, m)
    else:
        raw["messages"][-1:-1] = [q, m]
    view = _check(_measured(raw))
    assert len(view["first"]["selector"]["items"]) == 1 + int(same_turn and changed)
    assert ("aligned" in view["first"]) == bool(changed or not same_turn)
    assert view["observations"][-1]["conflicts"] == ([] if changed else ["shippingservice"])
    assert bool(view["observations"][-1]["aligned"]) == changed
    assert review.cohort({"run": view})["selector"]["runs"] == 1


def test_requests_after_visibility_are_new_but_existing_context_starts_reuse_one_turn_later():
    raw = fixture([result(size=20), result(size=50)], [result(size=7, status="error")])
    usage, rows = trajectory_cost.audit(raw, request_audit=True)
    view = review._after(rows, usage["llm_calls"], 2)
    assert view["visible_tokens"] == 70
    assert view["carried"] == 70
    assert view["requests"] == view["later_decisions"] == view["later_tool_batches"] == 1
    assert view["new_once"] == 7 and view["new_reused"] == 0
    assert view["subsequent_tool_context"] == 77
    terminal = review._after(rows, 3, 3)
    assert terminal["visible_tokens"] == 77 and not terminal["subsequent_tool_context"]
    for invalid in (0, True, 2.0, 4, None):
        with pytest.raises(ValueError):
            review._after(rows, 3, invalid)


def test_context_is_the_exact_sum_over_all_strictly_later_prefixes():
    raw = fixture([result(size=5)], [result(size=20), result(size=10)], [result(size=3)], [result(size=50)])
    usage, rows = trajectory_cost.audit(raw, request_audit=True)
    turns = usage["llm_calls"]
    for v in range(1, turns + 1):
        expected = sum(r["tokens_once"] for t in range(v + 1, turns + 1) for r in rows if r["turn"] < t)
        assert review._after(rows, turns, v)["subsequent_tool_context"] == expected


def test_context_mismatch_cannot_produce_costs_or_a_report(tmp_path, monkeypatch, capsys):
    raw = _measured(sequence())
    name = tmp_path / "FL02-r1.json"
    monkeypatch.setattr(review.trajectory_cost, "FILES", (name.name,))
    monkeypatch.setattr(review.trajectory_cost, "sources", lambda path: [name])
    monkeypatch.setattr(review.holmes_io, "read_response", lambda source: raw)
    path = tmp_path / "out.json"
    args = ["--out", str(path)]
    raw["metadata"]["tokens"]["tools_tokens"] += 1
    with pytest.raises(SystemExit):
        review.main(args)
    assert not path.exists()
    assert "private" not in capsys.readouterr().err
    raw["metadata"]["tokens"]["tools_tokens"] -= 1
    review.main(args)
    before = path.read_bytes()
    assert json.loads(before)["summary"] == json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit):
        review.main(args)
    assert path.read_bytes() == before
