"""Synthetic receipt prefixes and Kubernetes identities. No cluster access."""

import pytest

from scripts import event_subject_audit as audit
from scripts.event_subject_audit import hint, identity


def _read(op="logs shop", *, n=1, duration=0.100):
    return {"n": n, "op": op, "at": 1.0, "duration": duration, "digest": "a" * 64}


@pytest.mark.parametrize("op", ["logs shop", "logs shop main", "pods shop"])
def test_successful_single_pod_read_before_named_event(op):
    assert hint("events shop", 2, 1500, [_read(op)]) == "seen_pod"


@pytest.mark.parametrize("op", ["events", "pods shop", "events shop extra"])
def test_only_named_event_reads_are_candidates(op):
    assert hint(op, 2, 1500, [_read()]) == "not_named"


@pytest.mark.parametrize(
    "op",
    ["pods", "events", "logs shop-2", "logs backend shop", "services shop"],
)
def test_matching_a_substring_or_container_is_not_pod_evidence(op):
    assert hint("events shop", 2, 1500, [_read(op)]) == "none"


def test_no_hint_from_failed_current_or_future_reads():
    failed = _read()
    del failed["digest"]
    rows = [failed, _read(n=2), _read("pods shop", n=3)]
    assert hint("events shop", 2, 1500, rows) == "none"


@pytest.mark.parametrize(
    ("duration", "expected"),
    [(0.488, "seen_pod"), (0.489, "overlap"), (0.490, "overlap"), (0.600, "overlap")],
)
def test_strict_completion_margin_in_milliseconds(duration, expected):
    assert hint("events shop", 2, 1500, [_read(duration=duration)]) == expected


def test_one_completed_read_suffices_even_if_another_overlaps():
    rows = [_read(), _read("pods shop", n=2, duration=0.650)]
    assert hint("events shop", 3, 1500, rows) == "seen_pod"


@pytest.mark.parametrize("field", ["at", "duration"])
def test_receipt_without_timing_cannot_prove_completion(field):
    row = _read()
    del row[field]
    assert hint("events shop", 2, 1500, [row]) == "overlap"


@pytest.fixture
def pair():
    pod = {
        "kind": "Pod",
        "metadata": {"namespace": "store", "name": "shop", "uid": "current"},
    }
    event = {
        "kind": "Event",
        "metadata": {"namespace": "store", "name": "shop.123", "uid": "ev-1"},
        "involvedObject": {"kind": "Pod", **pod["metadata"]},
    }
    return event, pod


def test_exact_reference_survives_missing_api_version_and_pod_recreation(pair):
    event, pod = pair
    assert identity(event, pod) == "same"
    pod["metadata"]["uid"] = "replacement"
    assert identity(event, pod) == "other"


def test_same_named_event_can_legitimately_refer_to_another_pod(pair):
    event, pod = pair
    event["metadata"]["name"] = "shop"
    event["involvedObject"].update(name="other", uid="different")
    assert identity(event, pod) == "unrelated"


def test_no_future_success_or_failure_changes_a_hint():
    receipt = {**_read(), "lines": 5, "bytes": 32}
    request = {"n": 2, "op": "events shop", "at": 2.0, "duration": 0.01}
    later = {**receipt, "op": "pods shop", "n": 3, "at": 3.0}
    failed = audit.summary_of_prefix([receipt, request])["named"][0]
    ok = audit.summary_of_prefix([receipt, {**receipt, **request}, later])["named"][0]
    assert failed["hint"] == ok["hint"] == "seen_pod"
    assert failed["prior"] == ok["prior"] == [[1, "logs", 5, 1100]]
    assert not failed["recorded"] and ok["recorded"]


def test_duplicate_or_contradictory_event_receipts(pair):
    e, _ = pair
    assert audit.unique([e, e]) == [e]
    with pytest.raises(ValueError):
        audit.unique([e, {**e, "reason": "changed"}])


def test_public_counts_retain_the_budget_and_unmatched_subjects():
    data = audit.h.get(audit.FILE)
    summary = audit.summarize(data)
    sol, astra = summary["models"]["sol"], summary["models"]["astra"]
    assert (sol["calls"], astra["calls"]) == (960, 875)
    assert sol["seen_pod"] == 2 and sol["at_limit"] == 1 and astra["named"] == 0
    assert [s["same"] for s in summary["snapshots"].values()] == [71, 74]
    assert [s["no_active_match"] for s in summary["snapshots"].values()] == [11, 21]
    data["v4"]["FL06"]["sol"]["named"][0]["after"] = 1
    with pytest.raises(ValueError):
        audit.summarize(data)


def test_blank_identifiers_do_not_establish_identity(pair):
    event, pod = pair
    pod["metadata"]["uid"] = event["involvedObject"]["uid"] = " "
    assert identity(event, pod) == "unknown"


@pytest.mark.parametrize("side", ["pod", "ref", "both"])
def test_missing_uid_prevents_matching_by_name_alone(pair, side):
    event, pod = pair
    if side != "pod":
        del event["involvedObject"]["uid"]
    if side != "ref":
        del pod["metadata"]["uid"]
    assert identity(event, pod) == "unknown"


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("metadata", "namespace", "elsewhere"),
        ("involvedObject", "namespace", "elsewhere"),
        ("involvedObject", "name", "shop-2"),
        ("involvedObject", "kind", "Deployment"),
    ],
)
def test_exact_kind_namespace_and_name_even_if_uid_matches(pair, section, field, value):
    event, pod = pair
    event[section][field] = value
    assert identity(event, pod) == "unrelated"
