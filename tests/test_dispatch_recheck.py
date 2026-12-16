"""A syntactic repair may expose another issue. Recheck without sending or chaining edits."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_retry_order import _history
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced

from triage import dispatch_review

_LABEL = "app=private-value"


def _selected(item):
    result = item["result"]
    result["params"]["label_selector"] = _LABEL
    data = json.loads(result["data"])
    data["scope"]["label_selector"] = _LABEL
    result["data"] = json.dumps(data)
    return item


def _expose(prefix, field, expected_category, note):
    original = dispatch_review.plan(prefix)
    (initial,) = original.items
    assert initial.summary["category"] == expected_category
    fn = prefix[-1]["tool_calls"][0]["function"]
    value = json.loads(fn["arguments"])[field]
    token = json.dumps(value)
    assert fn["arguments"].count(token) == 1
    fn["arguments"] = fn["arguments"].replace(token, value)
    before = deepcopy(prefix)
    checked = dispatch_review.plan(prefix)
    assert before == prefix and checked.state == "ready"
    (notice,) = checked.items
    row = notice.summary
    assert row["action"] == "verify" and notice.params is None
    assert row["category"] == "arguments" and row["field"] == field
    assert row["reason"] == "check_repaired" and row["prior"] == [1]
    assert note in row["advice"] and "双引号" in row["advice"] and "预览" not in row["advice"]
    assert value not in repr(checked)


def test_quoted_selector_does_not_fix_an_address_projection():
    prefix = _prefix([_selected(_bad())], [_selected(query(SECOND))])
    _expose(prefix, "label_selector", "endpoint", "地址字符串")


@pytest.mark.parametrize("pattern", [None, "private-text"])
def test_quoted_selector_does_not_restore_lost_columns(pattern):
    options = {"label": _LABEL, "pattern": pattern}
    prefix = _prefix([_service(**options)], [_reduced(**options)])
    _expose(prefix, "label_selector", "table_columns", "筛选" if pattern else "列")


def test_quoted_time_does_not_relax_an_empty_window():
    messages, _ = _history({}, {"exclude_filter": None})
    _expose(messages[:3], "end_time", "log_retry", "上次快照")
