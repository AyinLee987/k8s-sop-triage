"""Check all log identities before a service-wide edit, independently of request order."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD, page
from test_reopen_overlap import _reply, _task
from test_trajectory_review import ARGS, SECRET, log_trace

from triage.reviewer import candidate

EMPTY = ("no_data", ARGS, "No logs")
OTHER = {**ARGS, "pod_name": "cartservice-y"}


def third(params=OTHER, status="success", text=None):
    if text is None:
        _, text = page(include=None, exclude=None, total=1, available=1, limit=25, matched=1, excluded=0)
        text = text.replace(POD, params["pod_name"]).replace(
            "Namespace: boutique", "Namespace: " + params["namespace"]
        )
    raw = log_trace([EMPTY], [EMPTY], [(status, params, text)])
    raw["tool_calls"][-1]["result"].update(params=deepcopy(params), data=text)
    return raw


def wrapped(text, params=OTHER, cid="2", name="fetch_pod_logs"):
    meta = json.dumps({"tool_call_id": cid, "tool_name": name})
    return (
        f"Params used for the tool call: {json.dumps(params)}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={meta}\n{text}"
    )


def check(raw, expected="check"):
    original = deepcopy(raw)
    task = _task(raw)
    assert SECRET not in json.dumps(task)
    ((index, finding),) = [
        (i, f) for i, f in enumerate(task["trace"]["findings"]) if f["code"] == "empty_logs_exclusion"
    ]
    assert finding["action"] == expected
    assert finding["calls"] == [i for i, c in enumerate(raw["tool_calls"], 1) if c["tool_call_id"] != "2"]
    reply = _reply(task, index)
    if expected == "reopen":
        assert candidate(raw, task, reply)["state"] == "proposed"
    else:
        with pytest.raises(ValueError, match="outside allowed scope"):
            candidate(raw, task, reply)
    assert original == raw


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "change",
    [
        "archive",
        "archive_body",
        "visible",
        "echo",
        "id",
        "tool",
        "truncated_header",
        "truncated_footer",
        "pod",
        "namespace",
        "missing_namespace",
        "duplicate_pod",
        "no_header",
        "ambiguous",
        "missing",
        "unknown",
        "mixed_case",
        "non_string",
        "duplicate_key",
        "invalid",
    ],
)
def test_apparently_unrelated_third_call_must_have_a_consistent_source(change, reverse):
    raw = third()
    fn = raw["messages"][-3]["tool_calls"][0]["function"]
    msg = raw["messages"][-2]
    result = raw["tool_calls"][-1]["result"]
    text = msg["content"]
    swapped = text.replace(OTHER["pod_name"], ARGS["pod_name"])
    if change == "archive":
        result["params"] = ARGS
    elif change == "archive_body":
        result["data"] = swapped
    elif change == "visible":
        msg["content"] = swapped
    elif change in ("echo", "tool", "id", "truncated_header"):
        msg["content"] = {
            "echo": wrapped(text, params=ARGS),
            "tool": wrapped(text, name="other"),
            "id": wrapped(text, cid="1"),
            "truncated_header": wrapped(text)[:30] + "\n" + text,
        }[change]
    elif change in ("pod", "namespace", "missing_namespace", "duplicate_pod", "truncated_footer", "no_header"):
        result["data"] = msg["content"] = {
            "pod": swapped,
            "namespace": text.replace("- Namespace: boutique", "- Namespace: elsewhere"),
            "missing_namespace": text.replace("- Namespace: boutique\n", ""),
            "duplicate_pod": text.replace("- Pod:", "- Pod: shippingservice-x\n- Pod:"),
            "truncated_footer": text[:-10],
            "no_header": swapped.split("Query Parameters:", 1)[-1],
        }[change]
    else:
        params = {
            "ambiguous": {**OTHER, "pod_name": "cartservice-shippingservice-x"},
            "missing": {k: v for k, v in OTHER.items() if k != "namespace"},
            "unknown": {**OTHER, "pod_name": "unknown-x"},
            "mixed_case": {**OTHER, "namespace": "Boutique"},
            "non_string": {**OTHER, "pod_name": [SECRET]},
        }
        args = {
            "duplicate_key": '{"pod_name":"shippingservice-x","pod_name":"cartservice-y","namespace":"boutique"}',
            "invalid": "{",
        }.get(change, json.dumps(params.get(change)))
        fn["arguments"] = args
        msg["content"] = SECRET
        result.pop("params")
        result.pop("data")
    if reverse:
        raw["tool_calls"].reverse()
    check(raw)


@pytest.mark.parametrize(
    "status,text", [("no_data", "No logs"), ("error", "request failed"), ("success", SECRET)]
)
def test_unrelated_source_is_not_inferred_from_filter_or_log_body(status, text):
    raw = third({**OTHER, "filter": "shippingservice"}, status, text + " shippingservice")
    check(raw, "reopen")
    raw["tool_calls"][-1]["result"]["params"] = ARGS
    check(raw)


@pytest.mark.parametrize("params", [OTHER, {**ARGS, "namespace": "elsewhere"}])
def test_complete_unrelated_source_can_be_set_aside_in_any_order(params):
    raw = third(params)
    msg = raw["messages"][-2]
    msg["content"] = wrapped(msg["content"], params=params)
    raw["tool_calls"].reverse()
    check(raw, "reopen")


def test_stale_permission_is_void_even_when_the_change_is_only_in_a_third_archive():
    raw = third()
    task = _task(raw)
    assert candidate(raw, task, _reply(task, 0))["state"] == "proposed"
    raw["tool_calls"][-1]["result"]["params"] = ARGS
    with pytest.raises(ValueError, match="trace has changed"):
        candidate(raw, task, _reply(task, 0))


@pytest.mark.parametrize("change", ["alias", "incomplete_archive", "multiple_containers"])
def test_other_pod_receipts_distinguish_unknown_targets_from_multiple_known_containers(change):
    raw = third({**OTHER, "pod": ARGS["pod_name"]} if change == "alias" else OTHER)
    result = raw["tool_calls"][-1]["result"]
    if change == "incomplete_archive":
        result["data"] = None
    if change == "multiple_containers":
        result["data"] = raw["messages"][-2]["content"] = result["data"].replace(
            "Total logs found", "- Container(s): Multiple containers\nTotal logs found"
        )
    check(raw, "reopen" if change == "multiple_containers" else "check")
