"""Check notification costs and missed fields with small generated calls and a byte vocabulary."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_drift_batch_meter import _meta
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import drift_notice_meter as meter
from scripts import drift_review_meter
from triage import drift_prompt


def _check(history):
    original = deepcopy(history)
    arms, omitted = meter.audit(history, lambda s: list(s.encode("utf8")))
    assert history == original
    assert not any(name in json.dumps([arms, omitted]) for name in ("private", "kubernetes.io", "boutique"))
    for name, row in arms.items():
        previous = b""
        sent = 0
        size = overlap = 0
        for i, m in enumerate(history):
            if m["role"] != "assistant":
                continue
            rows = history[:i]
            if i > 2 and name != "none" and (not sent or name == "all"):
                result = drift_prompt._prepare(rows, 1024, verified=True)
                if result:
                    sent += 1
                    rows = result["messages"]
            now = b"".join(drift_review_meter._wire(k).encode() for k in rows)
            size += len(now)
            overlap += next(
                (j for j, (a, b) in enumerate(zip(previous, now, strict=False)) if a != b), len(previous)
            )
            previous = now
        assert (row["prompts"], row["tokens"], row["shared"]) == (sent, size, overlap)
        # Each of these notes starts with two newlines escaped on the wire.
        assert row["added_tokens"] == row["added_bytes"] + 2 * row["actions"]
        assert row["unshared"] == size - overlap
        assert arms["none"]["shared"] - overlap == row["diverging_message"] + row["later_replies"]
    return arms, omitted


@pytest.mark.parametrize("reverse", [False, True])
def test_earliest_changed_receipt_counts_following_receipts_once(reverse):
    h = _raw([_meta(), query(ADDRESS)], [query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])["messages"]
    ids = [c["id"] for c in h[2]["tool_calls"]]
    h[3:5] = sorted(h[3:5], key=lambda m: ids.index(m["tool_call_id"]), reverse=reverse)
    arms, lost = _check(h)
    assert arms["all"]["actions"] == arms["all"]["prompts"] == 3
    assert arms["all"]["shorter_prefix"] == 2
    assert arms["first"]["prompts"] == arms["first"]["shorter_prefix"] == 1
    assert arms["first"]["later_replies"] == (0 if reverse else len(drift_review_meter._wire(h[4]).encode()))
    assert lost["omitted"] == 2 and lost["earlier_repeated"] == 1
    assert lost["shown_new"] == 2 and lost["shown_repeated"] == 0


def test_parallel_fields_all_retained_and_no_prefix_loss_after_last_prompt():
    arms, lost = _check(_raw([query(ADDRESS)], [_meta(), _meta(), query(IP, err=BAD_IP)])["messages"])
    assert arms["first"] == arms["all"]
    assert arms["all"]["actions"] == 3 and arms["all"]["prompts"] == 1
    assert arms["all"]["shorter_prefix"] == 0
    assert lost["affected"] == lost["omitted"] == 0


def test_healthy_inputs_and_known_repeat():
    arms, lost = _check(_raw([query(ADDRESS)], [query(ADDRESS)])["messages"])
    assert arms["none"] == arms["first"] == arms["all"] and not lost["with_first"]
    arms, lost = _check(_raw([_meta()], [_meta()])["messages"])
    assert lost["shown_repeated"] == lost["omitted"] == 1
    assert arms["first"]["shared"] == arms["all"]["shared"]


def test_partial_field_overlap_and_unknown_are_not_counted_as_duplicates():
    def fact(t, keys):
        return SimpleNamespace(turn=t, visible=t + 1, fields=set(keys), draft=False)

    lost = meter._omitted([fact(1, [1]), fact(2, [1, 2]), fact(2, [2]), fact(3, [])])
    assert lost["shown_unknown"] == lost["shown_mixed"] == lost["shown_new"] == 1
    assert lost["earlier_new"] == 1 and lost["shown_repeated"] == 0


def test_require_a_token_mismatch_not_just_a_shorter_message():
    assert meter._shared([[1, 2, 3], [4]], [[1, 2, 5], [4], [6]]) == (2, 1, 1)
    with pytest.raises(ValueError):
        meter._shared([[1, 2, 3]], [[1, 2], [3]])
    with pytest.raises(ValueError):
        meter._shared([[1]], [[1]])
