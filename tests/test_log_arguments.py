"""Synthetic request boundaries. No real errors, tool IDs, or log lines in the fixtures."""

import copy
import json

import pytest
from test_trajectory_review import ARGS, SECRET, log_trace

from scripts.trajectory_review import prepare
from triage import log_arguments as notes
from triage.reviewer import packet
from triage.trajectory import review

FIXED = {
    **ARGS,
    "start_time": "2025-01-01T00:00:00.100Z",
    "end_time": "2025-01-01T00:01:03Z",
    "filter": SECRET + "|other text",
}
ERR = 'Tool call failed: Missing param "namespace"'
META = 'tool_call_metadata={"tool_name":"fetch_pod_logs","tool_call_id":"0"}'
SEP = "=" * 80
LOG = (
    f"{SECRET}\n{SEP}\nLOG QUERY METADATA\n{SEP}\n- Pod: shippingservice-x\n- Namespace: boutique\n"
    f"Total logs found before filtering: 1\nDisplay: Showing latest 1 of 1 logs (0 omitted)\n{SEP}"
)


def broken(params=FIXED, key="filter", replacement=None):
    text = json.dumps(params)
    original = json.dumps(params[key])
    assert text.count(original) == 1
    return text.replace(original, params[key] if replacement is None else replacement)


def trace(first=None, *, later=None, same_turn=False):
    first = ("error", broken() if first is None else first, META + ERR + ":\n\n")
    later = [("success", FIXED, LOG)] if later is None else later
    raw = log_trace([first, *later]) if same_turn else log_trace([first], *[[step] for step in later])
    for call, (status, args, _) in zip(raw["tool_calls"], [first, *later], strict=True):
        call["result"].update(
            params=copy.deepcopy(args) if status == "success" else {}, error=ERR if status == "error" else None
        )
    return raw


def note(raw):
    return notes.inspect(raw, review(raw))


def row(raw):
    return note(raw)["rows"][0]


@pytest.mark.parametrize("key", ["filter", "exclude_filter", "start_time", "end_time"])
def test_quote_candidate_uses_only_one_request_without_normalizing_other_scalars(key):
    params = {**FIXED, "exclude_filter": "slow page"}
    raw = "  " + broken(params, key) + "\n"
    issue = notes.diagnose(raw)
    assert issue.key == key and issue.service == "shippingservice"
    assert issue.quoted == "  " + json.dumps(params) + "\n"
    assert issue.params == params
    assert SECRET not in repr(issue)


@pytest.mark.parametrize("replacement", ["", " ", "\r\n \t "])
def test_missing_value_is_not_silently_interpreted_as_no_filter(replacement):
    raw = broken(replacement=replacement)
    assert notes.diagnose(raw).quoted is None
    result = row(trace(raw, later=[("success", {**FIXED, "filter": None}, LOG)]))
    assert result["defect"] == "missing_value"
    assert result["comparisons"] == [{"call": 2, "turn": 2, "visible_from": 3, "changed": [], "exact": False}]


@pytest.mark.parametrize(
    "value",
    [
        "'",
        "foo.*",
        "foo|",
        "|abc",
        "[a]",
        "abc\\d",
        "abc/",
        "foo,,",
        "a| |b",
        "none",
        "NULL",
        "None",
        "undefined",
        "true",
        "false",
        "011",
        "missing, extra",
        "a" * 257,
        '"a" "x"',
        '{"namespace":"boutique"}',
        "null",
        "{}",
        "NaN",
        "Infinity",
        '""',
    ],
)
def test_ambiguous_or_valid_arguments_get_no_suggestion(value):
    raw = broken(replacement=value)
    assert notes.diagnose(raw) is None
    assert note(trace(raw)) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"pod_name": "other"},
        {"namespace": "other"},
        {"limit": True},
        {"limit": 101},
        {"start_time": "-1"},
        {"end_time": "2025-02-31T12:00:00Z"},
        {"end_time": "2025-01-01T00:00:00Z"},
        {"end_time": "2025-01-01T01:00:00Z"},
        {"exclude_filter": "null"},
        {"exclude_filter": []},
        {"extra": "x"},
        {"previous": False},
    ],
)
def test_narrow_schema_is_required(changes):
    assert notes.diagnose(broken({**FIXED, **changes})) is None


def test_reject_two_damaged_fields_or_duplicate_key_or_wrong_shape():
    for raw in [
        broken().replace('"boutique"', "boutique"),
        broken().replace("{", '{"filter": "ok",'),
        broken().replace("{", '{"na\\u006despace": "other",'),
        broken().replace('"limit"', '"unknown"'),
        {},
        None,
        "[]",
        "[[" * 2000,
        " " * 4096 + broken(),
        "{" + broken() + "}",
        json.dumps(FIXED),
        json.dumps({**FIXED, "filter": "null"}),
        broken(key="end_time", replacement=""),
    ]:
        assert notes.diagnose(raw) is None


def test_comparison_has_a_separate_visibility_boundary_and_requires_all_fields():
    raw = trace(
        later=[
            ("success", {**FIXED, "limit": 60, "end_time": "2025-01-01T00:01:04Z"}, LOG),
            ("success", dict(reversed(list(FIXED.items()))), LOG),
        ]
    )
    original = copy.deepcopy(raw)
    result = row(raw)
    assert raw == original
    assert result == {
        "call": 1,
        "turn": 1,
        "visible_from": 2,
        "service": "shippingservice",
        "field": "filter",
        "defect": "unquoted",
        "comparisons": [
            {"call": 2, "turn": 2, "visible_from": 3, "changed": ["end_time", "limit"], "exact": False},
            {"call": 3, "turn": 3, "visible_from": 4, "changed": [], "exact": True},
        ],
    }
    assert row(trace(same_turn=True))["comparisons"] == []
    assert row(trace(later=[])) == {**result, "comparisons": []}
    raw["tool_calls"].reverse()
    assert row(raw)["call"] == 3 and row(raw)["comparisons"][-1]["call"] == 1


@pytest.mark.parametrize(
    "change", ["other", "error", "status", "params", "id", "duplicate", "message", "broken", "metadata"]
)
def test_missing_namespace_attribution_needs_linked_corresponding_tool_error(change):
    raw = trace()
    result = raw["tool_calls"][0]["result"]
    msg = raw["messages"][1]
    if change == "other":
        result["error"] = ERR.replace("namespace", "pod_name")
    elif change == "error":
        raw["error"] = 0
    elif change == "status":
        result["status"] = "no_data"
    elif change == "params":
        result["params"] = {"namespace": "boutique"}
    elif change == "id":
        msg["content"] = msg["content"].replace('"0"', '"other"')
    elif change == "duplicate":
        raw["messages"].insert(2, msg)
    elif change == "message":
        msg["content"] += SECRET
    elif change == "metadata":
        msg["content"] = msg["content"].replace("{", '{"tool_call_id":"0",')
    else:
        msg["content"] = "tool_call_metadata={"
    assert note(raw) is None


@pytest.mark.parametrize(
    "change", ["empty", "echo", "footer", "pod", "unlinked", "status", "params", "error", "extension"]
)
def test_only_verified_replies_are_controls(change):
    raw = trace()
    msg = raw["messages"][3]
    result = raw["tool_calls"][1]["result"]
    if change == "empty":
        msg["content"] = LOG.replace(SECRET, "", 1)
    elif change == "echo":
        msg["content"] = "Only some text"
    elif change == "footer":
        msg["content"] = LOG.replace("boutique", "other")
    elif change == "pod":
        p = {**FIXED, "pod_name": "shippingservice-y"}
        raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = json.dumps(p)
        result["params"] = p
        msg["content"] = LOG.replace("shippingservice-x", "shippingservice-y")
    elif change == "unlinked":
        result.pop("params")
    elif change == "status":
        result["status"] = "no_data"
    elif change == "error":
        result["error"] = 0
    elif change == "extension":
        result["params"]["another"] = SECRET
    else:
        result["params"]["limit"] = 1
    view = note(raw)
    assert not view or not view["rows"][0]["comparisons"]


def test_local_only_batch_contract(tmp_path):
    src = tmp_path / "trace.json"
    raw = trace()
    src.write_text(json.dumps(raw), encoding="utf8")
    out = tmp_path / "batch"
    summary = prepare(src, out)
    assert summary["arguments_notes"] == 1 and summary["baseline_edits"] == 0
    key = next(iter(json.loads((out / "local/index.json").read_bytes())))
    assert json.loads((out / "packets" / f"{key}.json").read_bytes()) == packet(review(raw), key)
    local = out / "local" / key
    assert json.loads((local / "arguments.json").read_bytes()) == note(raw)
    text = (out / "local/arguments.md").read_text(encoding="utf8")
    assert "第 1 轮 #1" in text and "第 2 轮 #2" in text and "第 3 轮可见日志" in text
    for file in [local / "review.md", local / "arguments.json", out / "local/arguments.md"]:
        assert not any(
            v in file.read_text(encoding="utf8") for v in (SECRET, FIXED["pod_name"], FIXED["start_time"], META)
        )
