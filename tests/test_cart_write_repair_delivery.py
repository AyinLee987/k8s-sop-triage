import json

import pytest
from test_cart_write_repair import ARGS, BASE, FAIL, GOOD, row
from test_log_observer import fetch_pod_logs, sample
from test_log_window_capture import _sample

from triage import cart_write_repair as capture
from triage import log_observer


def _hidden(**claims):
    # The first row is missing from the actual response. It must still have the right scope.
    rows = [row(json.dumps({**json.loads(FAIL), **claims})), row(GOOD)]
    for item in rows:
        item.container = ARGS["pod_name"] + "/server"
    return (
        rows,
        ARGS,
        (BASE, BASE + 1000),
        ([rows[1]], 2, False, False, 0, 0),
        [(True, ("read", 1, False, 0)), (False, ("read", 1, False, 0))],
    )


@pytest.mark.parametrize("key", ["hostname", "pod", "pod_name", "namespace", "container", "container_name"])
def test_conflict_on_invisible_row_prevents_notice(key):
    with pytest.raises(ValueError):
        capture.measure(*_hidden(**{key: "other"}))


def test_private_aggregate_does_not_store_raw_data_or_claim_future_completeness():
    data = capture.measure(*_hidden(namespace="boutique", pod=ARGS["pod_name"]))
    outcome = data["outcome"]
    assert "example" not in str(data) and outcome["recognized"] == 2 and outcome["visible"] == 1
    for failure, label in (("previous", "前一容器"), ("current", "当前容器")):
        note = {
            "current": "read",
            "previous": "read",
            failure: "failed",
            "check": "cart_completions",
            **outcome,
        }
        text = log_observer.describe(note)
        assert "上限提高到 120" in text and label + "读取失败" in text
        assert "example" not in text and "行数不代表请求次数" in text
    assert "plans" not in data


@pytest.mark.parametrize("fault", ["short", "wrong", "multi", "total", "empty", "duplicate", "ambiguous"])
def test_do_not_accept_unverified_sources(fault):
    rows, args, window, result, reads = _hidden()
    if fault == "short":
        for item in rows:
            item.container = "server"
    if fault == "wrong":
        rows[0].container = "frontend-other/server"
    if fault == "multi":
        reads[0] = (True, ("read", 1, True, 0))
    if fault == "total":
        reads[0] = (True, ("read", 2, False, 0))
    if fault == "empty":
        rows[0].content = ""
    if fault == "duplicate":
        reads[0] = reads[1]
    if fault == "ambiguous":
        rows[0].content = '{"pod":"a","pod":"b"}'
    with pytest.raises(ValueError):
        capture.measure(rows, args, window, result, reads)


def test_bind_aggregate_to_exact_body_counts_and_bounds():
    (rows, args, window, result, reads), text = _sample()
    rows[0].container = args["pod_name"] + "/server"
    data = capture.measure(rows, args, window, result, reads)
    assert capture.finish(data, args, text)["state"] == "unobserved"
    for invalid in (
        text.replace('"sequence": 0', '"sequence": 1'),
        text.replace("Showing all 1", "Showing all 2"),
        text.replace(args["end_time"], "2025-12-31T23:58:17.302Z"),
    ):
        assert invalid != text
        with pytest.raises(ValueError):
            capture.finish(data, args, invalid)


@pytest.mark.parametrize(
    "extra",
    [
        "cart_pairs",
        "source_status",
        "window_bounds",
        "current_evidence",
        "omitted_levels",
        "payment_entries",
        "excluded_events",
    ],
)
def test_other_modes_remain_exclusive_and_do_not_result_in_extra_reads(extra):
    tool, p, _ = sample()
    result, note = log_observer.profile(fetch_pod_logs, tool, p, cart_completions=True, **{extra: True})
    assert note is None and result is p.result
    assert p.calls == 1 and tool._fetch_kubectl_logs.call_count == 2
