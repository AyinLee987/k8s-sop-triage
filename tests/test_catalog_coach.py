"""Live recommendation context is visible, source-bound and contains only counts."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD as DUMMY
from test_log_funnel import page
from test_recommendation_review import FRONT, POD, A, B, C, scene

from scripts import catalog_coach_audit as audit
from triage import catalog_coach as coach
from triage import tool_evidence


def _exchange(call, reply, params, body):
    req = call["tool_calls"][0]
    req["function"]["arguments"] = json.dumps(params)
    meta = {"tool_name": req["function"]["name"], "tool_call_id": req["id"]}
    reply["content"] = (
        tool_evidence._ECHO
        + json.dumps(params)
        + tool_evidence._END
        + tool_evidence._META
        + json.dumps(meta)
        + body
    )


def live():
    messages = scene()["messages"][:6]
    call, reply = messages[:2]
    data = json.loads(reply["content"])
    params = json.loads(call["tool_calls"][0]["function"]["arguments"])
    data["scope"].update(field_selector=None, label_selector=None)
    data.update(count=2, notes=[], stderr=None)
    params.update(filter_pattern=None, field_selector=None, label_selector=None)
    _exchange(call, reply, params, json.dumps(data))
    for at, pod in ((2, POD), (4, FRONT)):
        call, reply = messages[at : at + 2]
        rows = reply["content"].split("\n" + "=" * 80)[0].splitlines()
        n = len(rows)
        total = n + 23
        args, template = page(
            total=total,
            matched=total,
            excluded=0,
            available=total,
            limit=n,
            window=False,
            include=None,
            exclude=None,
        )
        args["pod_name"] = pod
        args.update(start_time="2025-01-01T00:00:00Z", end_time="2025-01-01T00:00:01Z")
        template = template.replace(
            "None (fetching logs available via `kubectl logs`)",
            "2025-01-01T00:00:00Z (UTC) to 2025-01-01T00:00:01Z (UTC)",
        )
        out = "\n".join([*rows, template.split("\n", n)[-1].replace(DUMMY, pod)])
        _exchange(call, reply, args, out)
    return messages


def test_context_before_report_does_not_export_rows():
    h = live()
    copy = deepcopy(h)
    assert coach.context(h[:2]) is None
    note = coach.context(h[:4])
    assert note["visible_from"] == 3 and note["width"] == [1, 1] and "route" not in note
    complete = coach.context(h)
    assert complete["decision"] == 4 and complete["route"]["visible_from"] == 4
    assert complete["route"]["interior"] == 2 and complete["route"]["singletons"] == 4
    assert h == copy and coach.context(h[:4]) == note
    txt = coach.describe(complete)
    assert "若实际版本" in txt and "GetProduct" in txt and "ListProducts" in txt
    for x in (A, B, C, POD, FRONT, "timestamp", "private-", "1735689600", "tool_call_id"):
        assert x not in txt + repr(complete)
    counts, refs = audit._measure(h)
    assert refs == {1, 2, 3} and counts["source_lead"] == 1 and counts["route_lead"] == 0


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 2)])
def test_issue_positions_stay_fixed_and_no_pending_batch_can_trigger(order):
    h = live()
    a = {"role": "assistant", "tool_calls": [m["tool_calls"][0] for m in h[::2]]}
    history = [a, *(h[2 * i + 1] for i in order)]
    assert coach.context(history[:-1]) is None
    view = coach.context(history)
    assert view["visible_from"] == view["route"]["visible_from"] == 2
    assert (
        view["image"]["issued"] == 1
        and view["lists"]["issued"] == 2
        and view["route"]["frontend"]["issued"] == 3
    )


@pytest.mark.parametrize(
    "bad", ["image", "duplicate", "notes", "count", "scope", "column", "filter", "wrong", "lookup"]
)
def test_invalid_or_filtered_tables_cannot_certify_the_release(bad):
    h = live()
    args, body = coach._response(h[0]["tool_calls"][0], h[1])
    table = json.loads(body)
    if bad == "image":
        table["rows"][0] = table["rows"][0].replace("v0.10.3", "v0.10.4")
    if bad == "duplicate":
        table["rows"].append(table["rows"][1])
        table["count"] += 1
    if bad == "notes":
        table["notes"] = ["truncated"]
    if bad == "count":
        table["count"] += 1
    if bad == "scope":
        table["scope"]["namespace"] = "other"
    if bad == "column":
        args["columns"] = args["columns"].replace("[0]", "[1]")
    if bad == "filter":
        args["filter_pattern"] = "v0.10.3"
    if bad == "wrong":
        table["rows"][1] = table["rows"][1].replace(POD, POD + "z")
    if bad == "lookup":
        args["columns"] = args["columns"].replace("metadata.name", "metadata.labels.app")
    _exchange(h[0], h[1], args, json.dumps(table))
    assert coach.context(h) is None


@pytest.mark.parametrize(
    "bad",
    [
        "status",
        "pause",
        "prefix",
        "namespace",
        "echo",
        "omitted",
        "bound",
        "alias",
        "timestamp",
        "process",
        "hostname",
    ],
)
def test_non_attributable_log_cannot_supply_the_list(bad):
    h = live()
    reply = h[3]
    if bad == "status":
        reply["status"] = "error"
    if bad == "pause":
        reply["pending_approval"] = True
    if bad == "alias":
        reply["data"] = "second channel"
    for kind, before, after in (
        ("prefix", POD + "/server:", "another/server:"),
        ("namespace", "- Namespace: boutique", "- Namespace: other"),
        ("echo", POD, POD + "z"),
        ("omitted", "23 omitted", "22 omitted"),
        ("bound", "2025-01-01T00:00:00Z", "2025-01-01T00:00:00.1Z"),
        ("timestamp", "1735689600.000", "1735689602.000"),
        ("process", "recommendationservice-server", "sidecar"),
        ("hostname", '{"timestamp":', '{"hostname":"other","timestamp":'),
    ):
        if kind == bad:
            assert before in reply["content"]
            reply["content"] = reply["content"].replace(before, after)
    assert coach.context(h) is None


def test_later_changed_version_withdraws_the_context_only_at_arrival():
    h = live()
    before = coach.context(h)
    a, b = deepcopy(h[:2])
    a["tool_calls"][0]["id"] = b["tool_call_id"] = "later"
    b["content"] = b["content"].replace('"100"', '"later"').replace("v0.10.3", "v0.10.4")
    assert coach.context([*h, a, b]) is None
    assert coach.context(h) == before and before is not None


def test_frontend_failure_never_negates_visible_recommendation_lists():
    h = live()
    h[5]["content"] = h[5]["content"].replace(FRONT + "/server:", "another/server:")
    assert "route" not in coach.context(h)


@pytest.mark.parametrize("earlier", [False, True])
@pytest.mark.parametrize("pod", [FRONT, POD])
@pytest.mark.parametrize("changed", ["replica", "version", "same"])
def test_partial_image_table_can_only_contradict_the_pair(earlier, pod, changed):
    h = live()
    a, b = deepcopy(h[:2])
    args, body = coach._response(a["tool_calls"][0], b)
    data = json.loads(body)
    (line,) = (s for s in data["rows"] if s.startswith(pod))
    if changed == "version":
        line = line.replace("v0.10.3", "v0.10.4")
    elif changed == "replica":
        line = line.replace(pod, pod + "z")
    data.update(rows=[line], count=1)
    args["filter_pattern"] = "v0"
    a["tool_calls"][0]["id"] = b["tool_call_id"] = "partial"
    _exchange(a, b, args, json.dumps(data))
    assert coach.context([a, b, *h[2:]]) is None
    full = [a, b, *h] if earlier else [*h, a, b]
    assert bool(coach.context(full)) == (changed == "same")


@pytest.mark.parametrize("earlier", [False, True])
@pytest.mark.parametrize("reversed_order", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_column_alias_or_order_cannot_hide_version_conflict(earlier, reversed_order, changed):
    h = live()
    a, b = deepcopy(h[:2])
    args, body = coach._response(a["tool_calls"][0], b)
    table = json.loads(body)
    if changed:
        table["rows"][1] = table["rows"][1].replace("v0.10.3", "v0.10.4")
    if reversed_order:
        args["columns"] = ",".join(reversed(args["columns"].split(",")))
        table["header"] = "IMG NAME"
        table["rows"] = [" ".join(reversed(row.split())) for row in table["rows"]]
    else:
        args["columns"] = args["columns"].replace("NAME:", "POD:")
        table["header"] = table["header"].replace("NAME", "POD")
    a["tool_calls"][0]["id"] = b["tool_call_id"] = "alias"
    _exchange(a, b, args, json.dumps(table))
    assert coach.context([a, b, *h[2:]]) is None
    full = [a, b, *h] if earlier else [*h, a, b]
    assert bool(coach.context(full)) != changed


@pytest.mark.parametrize("role", ["user", "assistant", "developer", "system"])
def test_only_current_question_supplies_evidence_and_call_numbers_do_not_restart(role):
    h = live()
    split = {"role": role, "content": "new investigation"}
    assert coach.context([*h[:4], split, *h[4:]]) is None
    a, b = deepcopy(h[4:])
    a["tool_calls"][0]["id"] = b["tool_call_id"] = "previous"
    note = coach.context([a, b, split, *h])
    assert note["image"]["issued"] == 2 and note["route"]["frontend"]["issued"] == 4
    assert note["decision"] == 5 + int(role == "assistant")
