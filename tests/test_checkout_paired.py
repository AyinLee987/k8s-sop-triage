"""Retrospective checkout counts must not broaden retry or log correction scope."""

import json
from copy import deepcopy

import checkout_paired_replay as control
import pytest
from test_checkout_markers import _audit, _make, _query
from test_tool_localization_query import _raw

from scripts import checkout_markers as cli
from triage import checkout_markers, log_funnel, log_stages

_END = "2025-01-01T00:00:10Z"


def _paired(**overrides):
    return _query(
        _make("pcspc"), **{"start_time": "-30", "end_time": _END, **overrides}
    )


@pytest.mark.parametrize("first,last", [("-30", _END), (_END, "-30"), ("-30", "-110")])
def test_supported_paired_offsets_reach_only_retrospective_observations(first, last):
    item = _paired(start_time=first, end_time=last)
    params = item["result"]["params"]
    text = item["result"]["data"]
    assert log_stages._scope(params) is None and not log_funnel.visible_totals(
        params, text
    )
    assert checkout_markers._marker_totals(params, text)["shown"] == 5
    raw = _raw([item])
    before = deepcopy(raw)
    [page] = _audit(raw)
    assert page["starts"] == 1 and page["paid"] == page["sent"] == 2
    assert [p["shape"] for p in page["gaps"]] == ["partial", "partial"]
    delta = control._trace(raw["messages"], raw["tool_calls"])
    assert (
        delta["prior_pages"] == 0
        and delta["added"][0]["adjacent"] == 2
        and "gaps" not in delta["added"][0]
    )
    assert before == raw


@pytest.mark.parametrize(
    "change",
    [
        {"end_time": "2025-01-01T00:03:00Z"},
        {"end_time": "2025-01-01T00:00:00Z"},
        {"end_time": "2025-01-01T00:00:01Z"},
        {"end_time": "-125"},
        {"end_time": "-10"},
        {"end_time": "-0"},
        {"end_time": "null"},
        {"start_time": "-2"},
        {"start_time": -30},
        {"start_time": "-86401"},
        {"start_time": "0"},
        {"pod_name": "checkoutservice-invalid.name"},
        {"namespace": "private"},
        {"container": "private"},
        {"limit": True},
    ],
)
def test_neither_an_unsupported_scope_nor_an_outside_marker_can_form_a_pair(change):
    assert not _audit(_raw([_paired(**change)]))


@pytest.mark.parametrize(
    "mode",
    [
        "clock",
        "stamp",
        "identity",
        "display",
        "source",
        "archive",
        "echo",
        "header",
        "second",
    ],
)
def test_require_exact_visible_archived_single_source_page(mode):
    item = _paired()
    original = item["result"]["data"]
    changes = {
        "clock": ("2025-01-01T00:02:00Z", "untrusted clock"),
        "stamp": (_END, "2025-01-01T00:00:11Z"),
        "display": ("Showing all 5", "Showing all 4"),
        "source": (
            "Total logs found",
            "- Container(s): Multiple containers\nTotal logs found",
        ),
        "header": ("Time Context:", "Unknown:"),
        "second": (
            "- Log time range:",
            "- Query executed at: 2025-01-01T00:01:00Z (UTC)\n- Log time range:",
        ),
    }
    if mode in changes:
        item["result"]["data"] = original.replace(*changes[mode])
        assert item["result"]["data"] != original
    raw = _raw([item])
    if mode == "archive":
        raw["tool_calls"][0]["result"]["data"] += "changed"
    if mode == "echo":
        msg = raw["messages"][3]
        msg["content"] = msg["content"].replace(_END, "2025-01-01T00:00:11Z", 1)
    if mode == "identity":
        raw["tool_calls"][0]["result"]["tool_call_id"] = "another"
    assert not _audit(raw)


def test_cli_makes_missing_rows_visible_without_claiming_order_linkage():
    item = _paired(limit=5)
    data = item["result"]["data"].replace("filtering: 5", "filtering: 15")
    item["result"]["data"] = data.replace(
        "Showing all 5 logs",
        "Showing latest 5 of 15 filtered logs (10 omitted)\n"
        + "\n".join(log_funnel._HINTS),
    )
    [p] = _audit(_raw([item]))
    cli.describe(p, None)
    assert (p["shown"], p["available"], p["omitted"]) == (5, 15, 10)
    summary = {"runs": 1, "reviewed": 1, "with_gaps": 1, "pages": 1, "adjacent": 2}
    result = cli.render(
        {"summary": summary, "runs": {"sample": {"pages": [p]}}, "between_ms": None}
    )
    assert (
        "显示 5/15 行" in result
        and "另有 10 行未显示" in result
        and "未关联订单" in result
    )
    assert "private" not in json.dumps(result)
