"""One-call guidance only for the exact verified prompt. All calls and tool receipts are synthetic."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_metadata import _REV
from test_drift_verified_prompt import _boundaries, _tails
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import BAD_IP, IP, query
from test_endpoint_retry import BOTH
from test_log_arguments import FIXED, broken
from test_table_columns import _service, _table
from test_tool_localization_query import _raw

from triage import drift_guidance as advice
from triage import drift_prompt, drift_repair, drift_revision


def _get(actor, rows, limit=4096, enable=True):
    before = deepcopy((actor.current, actor.first_verified, rows))
    result = actor.next_verified_input(rows, compacted=False, max_added_bytes=limit, repair_guidance=enable)
    assert (actor.current, actor.first_verified, rows) == before
    return result


def _revision(alias="R", **opts):
    return _table("replicasets", f"N:.metadata.name,{alias}:" + _REV, **opts)


def _mixed():
    h = _raw([_revision(), _service()])["messages"]
    replies = {m["tool_call_id"]: m for m in h[3:5]}
    h[3:5] = [replies[c["id"]] for c in reversed(h[2]["tool_calls"])]
    for i, msg in enumerate(h):
        msg["token_count"] = i
    return next(_boundaries(h))


def test_reversed_replies_attach_to_the_original_issued_numbers_without_raw_proposals():
    actor, rows, baseline = _mixed()
    assert _get(actor, rows, enable=False) == _get(actor, rows, enable=1) == baseline
    expanded = _get(actor, rows)
    left, right = _tails(rows, expanded)
    assert "#2" in left and "全部服务端口" in left
    assert "#1" in right and "完整键" in right and "其余列" in right
    assert all(advice._MARK in t and t.count(drift_prompt._VERIFIED) == 1 for t in (left, right))
    assert not any(
        w in left + right for w in ("jq_expr", "private", "boutique", "deployment.kubernetes.io", "secret")
    )
    assert "token_count" not in expanded[-1] and "token_count" in rows[-1]
    assert _get(actor, expanded) is None
    expanded[-1]["content"] = "damaged"
    assert _get(actor, rows)[-1]["content"] != "damaged"


def test_all_tied_additions_fit_or_all_fall_back_to_location_only():
    actor, rows, baseline = _mixed()
    expanded = _get(actor, rows)
    full_size = sum(len(v.encode()) for v in _tails(rows, expanded))
    minimum = sum(len(v.encode()) for v in _tails(rows, baseline))
    assert minimum < full_size
    assert _get(actor, rows, full_size) == expanded
    for cap in (minimum, full_size - 1):
        assert _get(actor, rows, cap) == baseline
    assert _get(actor, rows, minimum - 1) is None
    assert _get(actor, rows, True) is None


@pytest.mark.parametrize(
    "damage", ["exception", "opposite", "wrong_scope", "held", "new_warning", "wrong_issued"]
)
def test_comparison_failure_never_buries_the_original_issue(monkeypatch, damage):
    actor, rows, baseline = _mixed()
    original = drift_revision._compare

    def broken_compare(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs["issued"] == 1:
            return result
        if damage == "exception":
            raise RuntimeError("private")
        if damage == "held":
            return {"state": "unresolved"}
        if damage == "wrong_issued":
            result["issued"] = 99
        if damage == "opposite":
            result["tool_changed"] = True
        if damage == "wrong_scope":
            result["changes"] = [{"field": "namespace", "change": "changed"}]
        if damage == "new_warning":
            result["after"] = ["metadata_path"]
        return result

    monkeypatch.setattr(drift_revision, "_compare", broken_compare)
    assert _get(actor, rows) == baseline


def test_display_is_not_a_source_and_a_changed_or_compacted_prefix_gets_no_prompt():
    actor, rows, _ = _mixed()
    expected = _get(actor, rows)
    actor.current.clear()
    actor.latest.clear()
    assert _get(actor, rows) == expected
    assert actor.next_verified_input(rows, compacted=True, max_added_bytes=4096, repair_guidance=True) is None
    assert _get(actor, rows[:-1]) is None
    rows[2]["tool_calls"].reverse()
    assert _get(actor, rows) is None


def test_previous_receipt_does_not_authorize_a_new_notice_and_current_is_not_persisted():
    h = _raw([_bad()], [query(SECOND)], [query(SECOND.replace(".ip", ""))])["messages"]
    notes = []
    for actor, rows, base in _boundaries(h):
        result = _get(actor, rows)
        notes.append(_tails(rows, result) if result else [])
    assert advice._MARK not in notes[0][0]
    assert advice._NOTES["address"] in notes[1][0]
    assert not notes[2]


def test_a_shared_lookup_is_not_suggested_twice_and_filter_caution_stays_separate():
    h = _raw([_revision(), _revision("S"), _revision("T", pattern="SENSITIVE")])["messages"]
    actor, rows, _ = next(_boundaries(h))
    texts = _tails(rows, _get(actor, rows))
    assert sum("另用 jq" in t for t in texts) == 1
    assert any("发出 #2" in t and "可与 #1" in t for t in texts)
    assert any("发出 #3" in t and "整行" in t and "SENSITIVE" not in t for t in texts)


def test_window_and_missing_quote_are_not_inferred_from_a_future_receipt():
    h = _raw([_time({**FIXED, "start_time": "-300", "end_time": "null", "filter": None})], [_time()])[
        "messages"
    ]
    h[4]["tool_calls"][0]["function"]["arguments"] = broken()
    notes = []
    for actor, rows, base in _boundaries(h):
        notes.extend(_tails(rows, _get(actor, rows)))
    assert advice._NOTES["confirm_window"] in notes[0]
    assert advice._NOTES["quotes"] in notes[1]


def test_only_one_check_per_distinct_draft_and_no_reuse_between_inputs(monkeypatch):
    actor, rows, baseline = _mixed()
    seen = []
    original = drift_repair._step

    def record(prefix):
        seen.append(deepcopy(prefix))
        return original(prefix)

    monkeypatch.setattr(drift_repair, "_step", record)
    result = _get(actor, rows)
    assert result != baseline and len(seen) == 3
    assert seen[0] == rows[:3] and seen[1] != seen[2]
    assert _get(actor, rows) == result
    assert len(seen) == 6 and seen[:3] == seen[3:]


def test_wrong_batch_cannot_supply_a_checked_replacement(monkeypatch):
    actor, rows, baseline = _mixed()
    inspect = drift_repair._inspect

    def unrelated(batch, *, candidates):
        result = inspect(batch, candidates=candidates)
        changed = deepcopy(candidates[2].history)
        changed[-1]["tool_calls"][0]["id"] = "different-peer"
        candidates[2] = drift_repair._Batch(changed, edit=candidates[2].edit)
        return result

    monkeypatch.setattr(drift_repair, "_inspect", unrelated)
    assert _get(actor, rows) == baseline


def test_mutating_the_checked_target_also_invalidates_the_evidence(monkeypatch):
    h = _raw([_time({**FIXED, "start_time": "-300", "end_time": "null", "filter": None})])["messages"]
    actor, rows, baseline = next(_boundaries(h))
    assert _get(actor, rows) != baseline
    inspect = drift_repair._inspect

    def tamper(batch, *, candidates):
        result = inspect(batch, candidates=candidates)
        original = batch.history[-1]["tool_calls"][0]["function"]
        candidates[1].history[-1]["tool_calls"][0]["function"] = deepcopy(original)
        return result

    monkeypatch.setattr(drift_repair, "_inspect", tamper)
    assert _get(actor, rows) == baseline


def test_private_check_cannot_be_submitted_as_a_public_function():
    _, rows, _ = _mixed()
    prefix = rows[:3]
    assert drift_revision.compare(
        prefix, compacted=False, issued=2, replacement=drift_repair._Batch(prefix)
    ) == {"state": "invalid"}


def test_only_nested_ports_on_the_exact_address_error_in_reversed_batch():
    from scripts import drift_guidance_replay as audit
    from triage import decision_drift

    numeric = BOTH.replace("p:.ports", "secretName:[.ports[]?|.port]")
    h = _raw([query(IP, err=BAD_IP), query(numeric, err=BAD_IP)])["messages"]
    calls = h[2]["tool_calls"]
    by_id = {m["tool_call_id"]: m for m in h[3:5]}
    h[3:5] = [by_id[c["id"]] for c in reversed(calls)]
    actor, rows, base = next(_boundaries(h))
    assert _get(actor, rows, enable=False) == _get(actor, rows, enable=1) == base
    result = _get(actor, rows)
    left, right = _tails(rows, result)
    assert "#2" in left and left.endswith(advice._NESTED_PORTS)
    assert "若仍需端口" in left and "协议" in left
    assert "#1" in right and advice._MARK not in right
    assert not any(w in left for w in ("secretName", "jq_expr", "boutique", "Cannot index"))
    assert _get(actor, result) is None
    report = decision_drift.locate(h, compacted=False)
    plan = audit._expected(h, report)
    assert plan == {2: {2: ("nested_ports", advice._NESTED_PORTS)}}
    stripped, _, _ = audit._strip(rows, result, {c["id"]: i for i, c in enumerate(calls, 1)}, plan[2])
    assert stripped == base


@pytest.mark.parametrize("parent", ["ports", "x:.ports", "x:[.ports[]?|.port]"])
def test_no_nudge_if_slice_already_has_a_port_projection(parent):
    expr = BOTH.replace("{members:", "{" + parent + ",members:")
    actor, rows, base = next(_boundaries(_raw([query(expr, err=BAD_IP)])["messages"]))
    assert base and _get(actor, rows) == base


def test_empty_then_exact_then_address_only_repeat_has_one_port_note():
    h = _raw([query(BOTH)], [query(BOTH, err=BAD_IP)], [query(SECOND, err=BAD_IP)])["messages"]
    results = []
    for actor, rows, base in _boundaries(h):
        result = _get(actor, rows)
        results.append(any(advice._NESTED_PORTS in v for v in _tails(rows, result or rows)))
    assert results == [False, True, False]
    assert "依据草稿" in _tails(rows, result)[0]


def test_joint_cautions_share_only_leftover_budget_and_can_fail_independently(monkeypatch):
    batch = [_service(), query(BOTH, err=BAD_IP), query(BOTH.replace("members", "endpoints"), err=BAD_IP)]
    actor, rows, _ = next(_boundaries(_raw(batch)["messages"]))
    expanded = _get(actor, rows)
    tails = _tails(rows, expanded)
    assert sum(advice._NESTED_PORTS in t for t in tails) == 2
    total = sum(len(t.encode()) for t in tails)
    assert _get(actor, rows, total) == expanded
    fallback = _get(actor, rows, total - 1)
    assert advice._NOTES["confirm_all_ports"] in "".join(_tails(rows, fallback))
    assert advice._NESTED_PORTS not in "".join(_tails(rows, fallback))

    def broken(*a, **kw):
        raise ValueError("private")

    monkeypatch.setattr(advice, "_port_notes", broken)
    assert _get(actor, rows) == fallback


@pytest.mark.parametrize("current_error", [None, BAD_IP])
def test_repeated_combined_draft_keeps_port_note_only_on_current_exact_reply(current_error):
    from scripts import drift_guidance_replay as audit
    from triage import decision_drift

    h = _raw([query(BOTH, err=BAD_IP)], [query(BOTH, err=current_error)])["messages"]
    report = decision_drift.locate(h, compacted=False)
    expected = audit._expected(h, report)
    assert decision_drift.verified_actions(report)[-1]["kind"] == "repeated_address_access"
    for i, (actor, rows, base) in enumerate(_boundaries(h), 1):
        delivered = _get(actor, rows)
        (tail,) = _tails(rows, delivered)
        assert tail.count(advice._MARK) == int(i == 1 or current_error is not None)
        if i == 2:
            assert "依据草稿" in tail
            assert advice._NOTES["address"] not in tail
            assert (advice._NESTED_PORTS in tail) == (current_error is not None)
            assert (3 in expected) == (current_error is not None)
            if current_error:
                assert expected[3] == {2: ("nested_ports", advice._NESTED_PORTS)}
                assert _get(actor, rows, len(tail.encode()) - 1) == base
