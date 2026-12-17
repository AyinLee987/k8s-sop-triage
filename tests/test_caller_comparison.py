"""The two returned pages determine agreement, not the fixture or reference tuple."""

from copy import deepcopy

import pytest
from test_cart_slice_draft import _logs
from test_cart_slice_fields import _PATHS, _packet
from test_decision_correction import _walk
from test_endpoint_overlap_review import _exchange
from test_service_decision import _batch, _page

from scripts.cart_slice_dispatch import _batch as _pending
from triage import caller_comparison


def _pages(index=1, *, wrapped=False):
    reason, name = _PATHS[index]
    params, data, rows = _packet(reason, name, "aligned", wrapped)
    return (params, data), _page("service", service=name), rows


def _history(slices, service, *, reverse=False, first=True):
    a = _exchange(*slices, "slice")[:2]
    b = _exchange(*service, "service")[:2]
    batch = _batch(a, b) if first else _batch(b, a)
    if reverse:
        batch[1:] = reversed(batch[1:])
    return batch


def _compare(history, issued=1):
    before = deepcopy(history)
    note = caller_comparison.compare(history, issued=issued)
    assert before == history
    assert all(x not in repr(note) for x in ("private", "192.0.2", "grpc", "shippingservice", "TCP", "50051"))
    return note


@pytest.mark.parametrize("index", range(3))
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("first", [False, True])
def test_query_supplies_service_and_positions(index, wrapped, reverse, first):
    slices, service, _ = _pages(index, wrapped=wrapped)
    note = _compare(_history(slices, service, reverse=reverse, first=first), 1 if first else 2)
    assert note == {
        "turn": 1,
        "visible_from": 2,
        "service_issued": 2 if first else 1,
        "slice_issued": 1 if first else 2,
        "state": "matched",
        "member_rows": 1,
        "ready_addressed_rows": 1,
        "matched_rows": 1,
        "different_rows": 0,
        "selector_differs": False,
        "mapping_differs": False,
    }


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("mode", ["aligned", "selector", "other", "unknown", "mixed", "both"])
def test_actor_emits_original_comparison_only_after_the_adopted_batch(wrapped, mode):
    slices, service, rows = _pages(wrapped=wrapped)
    spec = service[1]["results"][0]
    if mode == "selector":
        spec["selector"]["app"] = "cartservice"
    if mode == "unknown":
        rows[1]["members"][0]["ready"] = None
    if mode in ("both", "other"):
        rows[1]["slicePorts"][0]["port"] += 1
    if mode == "both":
        spec["ports"][0]["targetPort"] += 1
    if mode == "mixed":
        rows[2].update(svc=rows[1]["svc"], slicePorts=deepcopy(rows[1]["slicePorts"]))
        rows[2]["slicePorts"][0]["port"] += 1
    replies = _history(slices, service, first=wrapped)[1:]
    question = _pending("shippingservice", wrapped, False)
    history = [*_logs(), question, *replies, {"role": "assistant", "content": "pending"}]
    early, _ = _walk(history[:-3], "fields")
    assert early.comparison is None and early.adopted["receipt"] == "awaiting"
    actor, steps = _walk(history, "fields")
    assert steps == [False, True, False]
    note = actor.comparison
    assert note["turn"] == 2 and note["visible_from"] == 3
    assert note["slice_issued"] == actor.adopted["issued"] == (2 if wrapped else 3)
    assert note["state"] == {"unknown": "no_witness", "mixed": "mixed", "other": "different"}.get(
        mode, "matched"
    )
    assert note["matched_rows"] == int(mode not in ("unknown", "other"))
    assert note["different_rows"] == int(mode in ("mixed", "other"))
    assert note["selector_differs"] == (mode == "selector")
    assert note["mapping_differs"] == (mode == "both")
    assert "shippingservice" not in repr(vars(actor))
    held, _ = _walk(history, None)
    assert held.comparison is None


@pytest.mark.parametrize(
    "case",
    [
        "public",
        "target",
        "both",
        "name",
        "protocol",
        "both_protocol",
        "both_name",
        "slice_name",
        "slice_protocol",
    ],
)
def test_compare_complete_returned_target_including_name_and_protocol(case):
    slices, service, rows = _pages()
    mapping = service[1]["results"][0]["ports"][0]
    exposed = rows[1]["slicePorts"][0]
    if case == "public":
        mapping["port"] += 1
    if case in ("target", "both"):
        mapping["targetPort"] += 1
    if case == "both":
        exposed["port"] += 1
    if case in ("name", "both_name"):
        mapping["name"] = "other"
    if case in ("slice_name", "both_name"):
        exposed["name"] = "other"
    if case in ("protocol", "both_protocol"):
        mapping["protocol"] = "UDP"
    if case in ("slice_protocol", "both_protocol"):
        exposed["protocol"] = "UDP"
    note = _compare(_history(slices, service))
    assert note["mapping_differs"] == (not case.startswith("slice_"))
    assert note["state"] == ("matched" if case == "public" or case.startswith("both") else "different")


@pytest.mark.parametrize(
    "case",
    [
        "wrong",
        "service",
        "early",
        "future",
        "extra",
        "wrong_id",
        "delayed",
        "missing",
        "status",
        "paused",
        "mixed",
        "echo",
        "other",
        "version",
        "bad_ip",
        "invalid_host",
        "name",
        "duplicate",
        "number",
        "string",
        "protocol",
        "partial",
        "many",
        "empty",
        "peer",
        "outer",
        "second",
        "projection",
        "compact",
        "short",
    ],
)
def test_no_comparison_when_no_single_verified_pair(case):
    slices, service, rows = _pages()
    spec = service[1]["results"][0]
    port = spec["ports"][0]
    if case == "other":
        service = _page("service", service="cartservice")
    if case == "version":
        service[1]["scope"]["api_version"] = "v2"
    if case == "bad_ip":
        rows[1]["members"][0]["addresses"] = ["not-an-ip"]
    if case == "invalid_host":
        rows[1]["members"][0]["addresses"] = ["fe80::1%eth0"]
    if case == "name":
        port["name"] = "INVALID"
    if case == "duplicate":
        rows[2]["sliceName"] = rows[1]["sliceName"]
    if case == "number":
        port["port"] = True
    if case == "string":
        port["targetPort"] = "grpc"
    if case == "protocol":
        port["protocol"] = "bad"
    if case == "partial":
        del port["name"]
    if case == "many":
        spec["ports"].append(deepcopy(port))
    if case == "empty":
        rows[1]["slicePorts"] = []
    if case == "peer":
        rows[0]["slicePorts"] = rows[1]["slicePorts"]
    if case == "outer":
        slices[1]["total_items_processed"] += 1
    if case == "second":
        spec["name"] = "cartservice"
    if case == "projection":
        service[0]["jq_expr"] = service[0]["jq_expr"].replace(".spec.ports", ".not_ports")
    if case == "compact":
        del service[0]["label_selector"]
    if case == "short":
        rows[1]["slicePorts"][0]["protocol"] = None
    msgs = _history(slices, service)
    if case == "early":
        msgs = [*_exchange(*service, "prior")[:2], *_exchange(*slices, "slice")[:2]]
    if case == "future":
        msgs.extend(_exchange(*service, "new")[:2])
    if case == "extra":
        a, b, _ = _exchange(*service, "extra")
        msgs[0]["tool_calls"].extend(a["tool_calls"])
        msgs.append(b)
    if case == "wrong_id":
        msgs[1]["tool_call_id"] = "missing"
    if case == "delayed":
        msgs.insert(1, {"role": "assistant", "content": "another"})
    if case == "missing":
        msgs.pop(1)
    if case == "status":
        msgs[1]["status"] = "error"
    if case == "paused":
        msgs[0]["pending_approval"] = False
    if case == "mixed":
        msgs[1]["arguments"] = "private"
    if case == "echo":
        msgs[1]["content"] = msgs[1]["content"].replace("boutique", "private", 1)
    assert _compare(msgs, {"wrong": True, "service": 2, "early": 2}.get(case, 1)) is None


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("case", ["same", "different", "unknown", "not_ready", "empty_addresses"])
def test_same_address_on_two_slice_rows_never_proves_distinct_backends(wrapped, case):
    slices, service, rows = _pages(wrapped=wrapped)
    # A second slice can include the original member during a change.
    keep = rows[2]["sliceName"]
    rows[2] = {**deepcopy(rows[1]), "sliceName": keep}
    member = rows[2]["members"][0]
    if case != "same":
        rows[2]["slicePorts"][0]["port"] += 1
    if case == "unknown":
        member["ready"] = None
    if case == "not_ready":
        member["ready"] = False
    if case == "empty_addresses":
        member["addresses"] = []
    note = _compare(_history(slices, service))
    assert note["member_rows"] == 2
    assert note["ready_addressed_rows"] == 1 + int(case in {"same", "different"})
    assert note["matched_rows"] == 1 + int(case == "same")
    assert note["different_rows"] == int(case == "different")
    assert note["state"] == ("mixed" if case == "different" else "matched")
