"""Compare synthetic wire requests with stored arguments, separately from token accounting."""

import csv
import json
from copy import deepcopy

import pytest
from test_trajectory_cost import SECRET, fixture, result

from scripts import trajectory_cost as cost

_KEYS = {"argument_change", "prior_sent", "sent_same_turn", "prior_params_relation"}
_PRIVATE = "private-wire-marker"
_MISSING = object()


def _wire(raw, *arguments):
    requests = [r["function"] for msg in raw["messages"] for r in msg.get("tool_calls", [])]
    for fn, arg in zip(requests, arguments, strict=True):
        if arg is _MISSING:
            del fn["arguments"]
        else:
            fn["arguments"] = arg
    return raw


def _rows(raw):
    original = deepcopy(raw)
    usage, old = cost.audit(raw)
    actual, rows = cost.audit(raw, request_audit=True)
    assert raw == original and actual == usage
    assert all(_KEYS.isdisjoint(row) for row in old)
    assert [{k: v for k, v in row.items() if k not in _KEYS} for row in rows] == old
    assert all(type(r["sent_same_turn"]) is int and r["sent_same_turn"] in (0, 1) for r in rows)
    assert all(type(r["prior_sent"]) is int for r in rows)
    assert not any(secret in json.dumps(rows) for secret in (SECRET, _PRIVATE))
    return rows


def test_parallel_request_order_reply_order_and_archive_order_are_distinct():
    saved = {"a": 1, "b": 2}
    full = json.dumps({**saved, "optional": None})
    reordered = '{ "optional" : null, "b":2, "a":1 }'
    raw = fixture([result(params=saved) for _ in range(3)], [result(params=saved)])
    _wire(raw, full, json.dumps(saved), reordered, full)
    raw["tool_calls"].reverse()
    # Sent #4, #3, #2 together, then #1. Within the batch, replies arrive in reverse.
    rows = _rows(raw)
    assert [r["call"] for r in rows] == [2, 3, 4, 1]
    assert [r["prior_params"] for r in rows] == [0, 2, 2, 2]
    assert [r["prior_params_relation"] for r in rows] == ["none", "different", "equal", "equal"]
    assert [r["prior_sent"] for r in rows] == [4, 0, 0, 4]
    assert [r["sent_same_turn"] for r in rows] == [1, 0, 0, 0]
    assert [r["argument_change"] for r in rows] == ["drop_null", "same", "drop_null", "drop_null"]


@pytest.mark.parametrize(
    "sent,saved,change",
    [
        ({"a": 1, "b": None}, {"b": None, "a": 1}, "same"),
        ({"a": None, "b": None, "c": []}, {"c": []}, "drop_null"),
        ({"a": False}, {"a": False, "b": None}, "add_null"),
        ({"a": "null"}, {}, "different"),
        ({"a": [None]}, {"a": []}, "different"),
        ({"a": {"b": None}}, {"a": {}}, "different"),
        ({"a": {}}, {"a": {"b": None}}, "different"),
        ({"a": 1, "b": None}, {"a": True}, "different"),
        ({"a": [True]}, {"a": [1]}, "different"),
        ({"a": 1}, {"a": 1.0}, "different"),
        ({"a": None}, {"b": None}, "different"),
    ],
)
def test_only_top_level_null_additions_and_drops_get_special_labels(sent, saved, change):
    raw = _wire(fixture([result(params=saved)]), json.dumps(sent))
    (row,) = _rows(raw)
    assert row["argument_change"] == change


def test_prior_sent_uses_tool_and_typed_decoded_value_even_if_archive_and_status_change():
    raw = fixture(
        [result(params={}, status="error")],
        [result(params={})],
        [result(params={})],
        [result(params={"flag": True})],
        [result(params={}, name="fetch_skill")],
    )
    _wire(raw, '{"flag":true}', '{"flag":1}', '{"flag":1.0}', '{ "flag" : true }', '{"flag":true}')
    rows = _rows(raw)
    assert [r["prior_sent"] for r in rows] == [0, 0, 0, 1, 0]
    expected = ["none", "different", "different", "none", "none"]
    assert [r["prior_params_relation"] for r in rows] == expected


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "null",
        '"string"',
        '{"a":',
        '{"a":1,"a":1}',
        '{"obj":{"x":1,"x":2}}',
        '{"x":1e9999}',
        '{"x":NaN}',
        '{"x":-Infinity}',
        r'{"x":"\ud800"}',
        r'{"\udfff":null}',
        r'{"nested":[{"x":"\ud800\ud800"}]}',
    ],
)
def test_invalid_strings_never_count_as_valid_repeated_requests(text):
    raw = fixture([result(params={})], [result(params={})], [result(params={})])
    rows = _rows(_wire(raw, text, text, '{"other":' + _PRIVATE + "}"))
    assert [r["argument_change"] for r in rows] == ["invalid"] * 3
    assert [r["prior_sent"] for r in rows] == [0, 0, 0]
    assert [r["prior_params"] for r in rows] == [0, 1, 1]
    assert [r["prior_params_relation"] for r in rows] == ["none", "same_invalid", "other_invalid"]


def test_a_valid_surrogate_pair_matches_the_same_literal_character():
    params = {"key": "\U0001f50e"}
    raw = fixture([result(params=params)], [result(params=params)])
    rows = _rows(_wire(raw, r'{"key":"\ud83d\udd0e"}', json.dumps(params, ensure_ascii=False)))
    assert [r["argument_change"] for r in rows] == ["same", "same"]
    assert rows[1]["prior_sent"] == 1 and rows[1]["prior_params_relation"] == "equal"


@pytest.mark.parametrize("first,second", [("{}", "{bad}"), ("{bad}", "{}")])
def test_valid_empty_object_and_malformed_request_are_distinct_in_either_order(first, second):
    raw = fixture([result(params={})], [result(params={})])
    _, later = _rows(_wire(raw, first, second))
    assert later["prior_params"] == 1 and later["prior_params_relation"] == "other_invalid"
    assert not later["prior_sent"] and not later["sent_same_turn"]


@pytest.mark.parametrize("arg", [_MISSING, None, {}, 0, True])
def test_absent_or_decoded_request_is_unavailable_in_both_directions(arg):
    raw = fixture(*([result(params=values)] for values in ({}, {}, {"k": 1}, {"k": 1})))
    rows = _rows(_wire(raw, arg, "{}", '{"k":1}', arg))
    assert [r["argument_change"] for r in rows] == ["unavailable", "same", "same", "unavailable"]
    assert [r["prior_params_relation"] for r in rows] == ["none", "unknown", "none", "unknown"]
    assert not any(r["prior_sent"] for r in rows)


def test_missing_archived_params_and_unrecognized_tools_cannot_be_compared_to_empty_objects():
    raw = fixture([result()], [result(name=SECRET, params={})], [result(name=SECRET, params={})])
    del raw["tool_calls"][0]["result"]["params"]
    rows = _rows(_wire(raw, "{}", "{}", "{}"))
    assert [r["argument_change"] for r in rows] == ["unavailable"] * 3
    assert all(not r["prior_params"] and not r["prior_sent"] for r in rows)
    assert all(r["prior_params_relation"] == "none" for r in rows)


def test_missing_archive_params_do_not_erase_a_known_issuance():
    raw = fixture([result(params={})], [result(params={})])
    del raw["tool_calls"][0]["result"]["params"]
    first, later = _rows(_wire(raw, "{}", "{}"))
    assert first["argument_change"] == "unavailable"
    assert later["prior_sent"] == 1 and later["prior_params"] == 0
    assert later["prior_params_relation"] == "none"


def test_opt_in_cli_matches_analysis_without_exporting_inputs_or_changing_default(tmp_path, capsys):
    path = tmp_path / cost.FILES[0]
    raw = fixture([result(params={SECRET: _PRIVATE})], [result(params={})], [result(params={})])
    _wire(raw, json.dumps({SECRET: _PRIVATE}), _PRIVATE, SECRET)
    path.write_text(json.dumps(raw), encoding="utf8")
    before = path.read_bytes()
    plain, plain_rows = cost.analyze(path)
    summary, rows = cost.analyze(path, request_audit=True)
    assert "request_audit" in summary and "request_audit" not in plain
    assert summary["request_audit"]["argument_change"] == {"same": 1, "invalid": 2}
    assert summary["request_audit"]["prior_params_relation"] == {"none": 2, "other_invalid": 1}
    assert {k: v for k, v in summary.items() if k != "request_audit"} == plain
    assert all(_KEYS.isdisjoint(row) for row in plain_rows)
    for name, options, expected, calls in (
        ("default", [], plain, plain_rows),
        ("audit", ["--request-audit"], summary, rows),
    ):
        out = tmp_path / name
        assert cost.main([str(path), "--out", str(out), *options]) == 0
        assert json.loads((out / "summary.json").read_bytes()) == expected
        with (out / "calls.csv").open(encoding="utf8", newline="") as stream:
            actual = list(csv.DictReader(stream))
        assert actual == [{k: str(v) for k, v in row.items()} for row in calls]
        streams = capsys.readouterr()
        text = streams.out + streams.err + "".join(p.read_text(encoding="utf8") for p in out.iterdir())
        assert SECRET not in text and _PRIVATE not in text
    assert path.read_bytes() == before
