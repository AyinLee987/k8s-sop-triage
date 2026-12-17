"""A later read must be independently bound even if its reply is nonempty."""

import json
from copy import deepcopy

import pytest
from test_cart_slice_fields import _PATHS, _packet
from test_decision_repeat_controls import _read
from test_endpoint_dispatch import CORRECT
from test_endpoint_overlap_review import _exchange
from test_endpoint_query import BAD_IP, query
from test_field_evidence import _SERVICE
from test_field_recheck import _repeat
from test_table_columns import _table
from test_tool_localization_query import _raw

from triage import field_recheck


def _observe(messages, kind="address_field"):
    before = deepcopy(messages)
    note = field_recheck.review(messages, source=1, kind=kind)
    assert before == messages
    assert note["source"] == 1
    assert not any(value in repr(note) for value in ("private", "peers", "192.0.2", "shippingservice", "grpc"))
    return note


def _compact(item):
    params = item["result"]["params"]
    item["result"]["params"] = {k: v for k, v in params.items() if v is not None}
    return item


@pytest.mark.parametrize("omit", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("refused", [True, False])
def test_each_later_probe_keeps_its_own_values(omit, reverse, refused):
    batch = [_read(False), _repeat(), _read(True), query(CORRECT, [{"peers": ["private"]}] * 10)]
    if omit:
        batch = list(map(_compact, batch))
    msgs = _raw([_read(True)], batch, [_repeat() if refused else _read(True)])["messages"]
    if reverse:
        msgs[-7:-3] = reversed(msgs[-7:-3])
    note = _observe(msgs[:-2])
    assert note["pending"] == [6]
    rows = note["last"]
    assert [r["issued"] for r in rows] == [2, 3, 4, 5]
    assert rows[0]["evidence"] == {"scope": "slices", "state": "missing", "rows": 10, "populated": 0}
    assert rows[1] == {"turn": 2, "issued": 3, "state": "repeat_text"}
    assert rows[2]["evidence"] == {"scope": "slices", "state": "complete", "rows": 10, "populated": 10}
    assert rows[3]["state"] == "nonempty" and rows[3]["evidence"] == {"state": "unverified"}
    if refused:
        assert _observe(msgs)["last"] == [{"turn": 3, "issued": 6, "state": "repeat_text"}]
    else:
        (fresh,) = _observe(msgs)["last"]
        assert fresh["issued"] == 6 and fresh["evidence"]["state"] == "complete"


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("status", "unverified"),
        ("bad_echo", "unverified"),
        ("name", None),
        ("error", "diagnostic"),
        ("empty", "empty"),
        ("repeat", "repeat_text"),
        ("mixed", None),
    ],
)
@pytest.mark.parametrize("omit", [False, True])
def test_no_sibling_fallback(mode, expected, omit):
    item = {"empty": query(CORRECT), "error": query(CORRECT, err=BAD_IP), "repeat": _repeat()}.get(
        mode, _read(True)
    )
    msgs = _raw([_read(True)], [_read(True), _compact(item) if omit else item])["messages"]
    second_id = msgs[-4]["tool_calls"][1]["id"]
    (row,) = [m for m in msgs if m.get("tool_call_id") == second_id]
    if mode == "status":
        row["status"] = "error"
    elif mode == "bad_echo":
        row["content"] = row["content"].replace("boutique", "private", 1)
    elif mode == "name":
        row["name"] = "private"
    elif mode == "mixed":
        row["arguments"] = "private"
    if expected is None:
        assert field_recheck.review(msgs, source=1, kind="address_field") is None
        return
    first, second = _observe(msgs)["last"]
    assert first["evidence"]["state"] == "complete"
    assert second == {"issued": 3, "turn": 2, "state": expected}


@pytest.mark.parametrize("omit", [False, True])
@pytest.mark.parametrize("complete", [False, True])
def test_table_without_optional_parameters_has_its_own_coverage(omit, complete):
    item = _table("services", ",".join(_SERVICE), count=2)
    result = item["result"]
    b = "private" if complete else "<none>"
    result["data"] = json.dumps({**json.loads(result["data"]), "rows": ["a 80 application", f"b 443 {b}"]})
    msgs = _raw([item], [_compact(deepcopy(item)) if omit else item])["messages"]
    (row,) = _observe(msgs, "table_fields")["last"]
    assert row["evidence"] == {
        "scope": "page",
        "state": "complete" if complete else "partial",
        "rows": 2,
        "populated": 1 + int(complete),
    }


@pytest.mark.parametrize("reason,name", _PATHS)
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("omit", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_only_targeted_caller_is_measured_again(reason, name, wrapped, omit, empty):
    params, data, rows = _packet(reason, name, "aligned", wrapped)
    first, a, _ = _exchange(params, data, "first")
    if empty:
        rows[1]["slicePorts"] = []
    if omit:
        params = {k: v for k, v in params.items() if v is not None}
    second, b, _ = _exchange(params, data, "second")
    msgs = [first, a, second, b, {"role": "assistant", "content": "pending"}]
    (row,) = _observe(msgs, "caller_ports")["last"]
    assert row["evidence"] == {
        "scope": "caller_slices",
        "state": "missing" if empty else "complete",
        "rows": 1,
        "populated": int(not empty),
    }


@pytest.mark.parametrize("kind", ["bad", "caller_ports", "table_fields", 0, []])
def test_wrong_kind_cannot_promote_a_nonempty_reply(kind):
    msgs = _raw([_read(True)], [_read(True)])["messages"]
    assert _observe(msgs, kind)["last"][0]["evidence"] == {"state": "unverified"}
