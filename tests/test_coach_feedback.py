"""Bind experiment hints to synthetic, model-visible replies without changing the tool output."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, REQUIRED, query
from test_log_arguments import ERR, FIXED, SECRET, broken
from test_query_comparison import COMPILE, ITERATE, SELECTOR, entry
from test_query_visibility import PRIVATE
from test_table_columns import _CASES, _REPAIRED, _service, _table
from test_tool_coach_log import _pair
from test_tool_localization_query import _BAD_EXPR, _raw
from test_tool_localization_query import _table as generic

from triage import coach_feedback as feedback
from triage import tool_coach, tool_evidence

_KEY = "tool_coach_hint"


def _log(args=None):
    assistant, reply = _pair(args)
    [request] = assistant["tool_calls"]
    # Use the same JSON spacing and insertion order as the upstream serializer.
    meta = {"tool_name": request["function"]["name"], "tool_call_id": request["id"]}
    reply["content"] = tool_evidence._META + json.dumps(meta) + ERR + ":\n\n"
    return request, reply


def _query(item):
    assistant, reply = _raw([item])["messages"][2:4]
    [request] = assistant["tool_calls"]
    return request, reply


def _tag(reply, value, **extra):
    echo, sep, payload = reply["content"].partition(tool_evidence._META)
    assert sep
    meta, end = json.JSONDecoder().raw_decode(payload)
    marked = {_KEY: value, **meta}
    marked.update(extra)
    return {**reply, "content": echo + sep + json.dumps(marked) + payload[end:]}


def _hint(request, reply):
    assert feedback.KEY == _KEY
    original = deepcopy((request, reply))
    [advice] = tool_coach.advise([{"role": "assistant", "tool_calls": [request]}, reply])
    value = feedback.hint(request, reply)
    assert isinstance(value, str) and value.strip() and value.isascii()
    assert any(c.isalpha() for c in value)
    assert value == feedback.hint(request, reply)
    assert original == (request, reply)
    for private in (
        SECRET,
        PRIVATE,
        ERR,
        "private-id",
        "private-filter",
        "private-value",
        "shippingservice-x",
        "2025-",
        "SYNTH_1",
        "PORT_27",
        "IMG_B",
        "Cannot index",
        "invalid array index",
        "unexpected token",
    ):
        assert private not in value
    assert advice.summary["action"] in {"preview", "manual"}
    return value


def _roundtrip(request, reply):
    value = _hint(request, reply)
    marked = _tag(reply, value)
    original = deepcopy((request, reply, marked))
    clean, tagged = feedback.visible(request, marked)
    assert clean == reply and tagged is True
    assert original == (request, reply, marked)
    assert feedback.hint(request, marked) is None
    with pytest.raises(ValueError):
        feedback.visible(request, reply)
    assert original == (request, reply, marked)
    return value


@pytest.mark.parametrize("field", ["filter", "exclude_filter", "start_time", "end_time"])
def test_log_hint_restores_original_metadata_without_outer_name_or_parameter_echo(field):
    args = broken(FIXED | {"exclude_filter": "private-filter"}, field)
    request, reply = _log(args)
    assert "name" not in reply and reply["content"].startswith(tool_evidence._META)
    assert field in _roundtrip(request, reply)


def test_missing_filter_is_distinct_from_a_recoverable_quote_and_cannot_borrow_its_hint():
    request, reply = _log(broken(replacement=""))
    reply["name"] = "fetch_pod_logs"
    missing = _roundtrip(request, reply)
    correctable = _hint(*_log())
    assert "filter" in missing and missing != correctable
    with pytest.raises(ValueError):
        feedback.visible(request, _tag(reply, correctable))


@pytest.mark.parametrize(
    "item",
    [
        query(IP, err=BAD_IP),
        query(REQUIRED, err=ITERATE),
        _service(label="app=private-filter", pattern="private-value"),
        _table(_CASES[1][0], _CASES[1][1], error=_CASES[1][2]),
        _table(_CASES[2][0], _CASES[2][1], error=_CASES[2][2]),
        generic(".metadata.name", SELECTOR, field_selector="private-filter=="),
        entry(expr=_BAD_EXPR, error=COMPILE),
    ],
)
def test_table_and_jq_round_trip_preserves_full_parameters_header_and_body(item):
    request, reply = _query(item)
    assert reply["content"].startswith(tool_evidence._ECHO)
    _roundtrip(request, reply)


@pytest.mark.parametrize(
    "item",
    [
        query(ADDRESS, OK),
        query(IP, err=BAD_IP, version="v1"),
        _table("services", _REPAIRED, count=1),
        _service(notes=["private-value"]),
    ],
)
def test_ineligible_untagged_replies_are_unchanged_and_reject_an_injected_hint(item):
    request, reply = _query(item)
    before = deepcopy((request, reply))
    assert feedback.hint(request, reply) is None
    assert feedback.visible(request, reply) == (reply, False)
    with pytest.raises(ValueError):
        feedback.visible(request, _tag(reply, _hint(*_log())))
    assert before == (request, reply)


@pytest.mark.parametrize(
    "change", ["hint", "id", "tool", "competing", "duplicate", "outer", "echo", "bare", "body", "image"]
)
def test_neither_edited_nor_misplaced_annotations_can_authorize_a_query(change):
    request, reply = _query(query(IP, err=BAD_IP))
    value = _hint(request, reply)
    tagged = _tag(reply, value)
    text = tagged["content"]
    if change == "hint":
        tagged = _tag(reply, value + " private-value")
    elif change == "id":
        tagged = _tag(reply, value, tool_call_id="private-id")
    elif change == "tool":
        tagged = _tag(reply, value, tool_name="kubernetes_tabular_query")
    elif change == "competing":
        tagged = _tag(reply, value, endpoint_query_hint=value)
    elif change == "duplicate":
        key = json.dumps(_KEY)
        tagged["content"] = text.replace(key + ":", key + ":" + json.dumps(value) + "," + key + ":", 1)
    elif change == "outer":
        tagged = {**reply, _KEY: value}
    elif change == "echo":
        tagged["content"] = text.replace("boutique", "other", 1)
    elif change == "bare":
        tagged["content"] = text.split("\n", 1)[1]
    elif change == "body":
        tagged["content"] = text.replace("Cannot index", "Cannot compare", 1)
    elif change == "image":
        tagged["images"] = ["private-value"]
    before = deepcopy((request, tagged))
    with pytest.raises(ValueError):
        feedback.visible(request, tagged)
    assert before == (request, tagged)


def test_first_party_name_and_id_must_follow_the_hint_in_the_original_serializer_order():
    request, reply = _log()
    value = _hint(request, reply)
    altered = {"tool_name": "fetch_pod_logs", "tool_call_id": request["id"], _KEY: value}
    text = tool_evidence._META + json.dumps(altered) + ERR + ":\n\n"
    with pytest.raises(ValueError):
        feedback.visible(request, {**reply, "content": text})


def test_a_marker_lookalike_in_an_ordinary_result_is_data_not_metadata():
    marker = tool_evidence._META + json.dumps({_KEY: "private-value"})
    request, reply = _query(query(ADDRESS, [{"ready": [marker]}]))
    assert _KEY in reply["content"]
    assert feedback.hint(request, reply) is None
    assert feedback.visible(request, reply) == (reply, False)


@pytest.mark.parametrize("change", ["whitespace", "outer_duplicate", "broken_json"])
def test_a_misplaced_or_damaged_log_annotation_cannot_pass_as_an_unmarked_reply(change):
    request, reply = _log()
    tagged = _tag(reply, _hint(request, reply))
    if change == "whitespace":
        tagged["content"] = " " + tagged["content"]
    elif change == "outer_duplicate":
        tagged[_KEY] = "private-value"
    else:
        assert "}" + ERR in tagged["content"]
        tagged["content"] = tagged["content"].replace("}" + ERR, ERR, 1)
    with pytest.raises(ValueError):
        feedback.visible(request, tagged)


def test_an_ordinary_unhinted_log_line_can_itself_mention_the_marker():
    request, reply = _log(json.dumps(FIXED))
    reply["content"] = reply["content"].replace(ERR + ":\n\n", json.dumps({_KEY: "private-value"}))
    assert feedback.hint(request, reply) is None
    assert feedback.visible(request, reply) == (reply, False)


@pytest.mark.parametrize("mode", feedback.MODES)
def test_label_hint_only_restores_the_exact_previous_text_for_the_same_verified_error(mode):
    kind, columns, error, *_ = _CASES[1]
    req, reply = _query(_table(kind, columns, error=error))
    old = r"Keep the full service label key. Escape the dot in kubernetes\.io/service-name."
    current = feedback.hint(req, reply, mode=mode)
    assert "kubernetes_jq_query" in current and "same scope" in current and "row filter" in current
    assert "Escape the dot" not in current
    for note in [old, current]:
        assert feedback.visible(req, _tag(reply, note), mode=mode) == (reply, True)
    with pytest.raises(ValueError):
        feedback.visible(req, _tag(reply, old + " "), mode=mode)
    with pytest.raises(ValueError):
        feedback.visible(req, reply, mode=mode)
    other, other_reply = _query(_service())
    with pytest.raises(ValueError):
        feedback.visible(other, _tag(other_reply, old), mode=mode)


@pytest.mark.parametrize("mode", feedback.MODES)
def test_new_dispatch_rejects_a_serializer_replacing_current_advice_with_legacy_text(mode):
    from test_coach_adapter import Result, ToolCallResult

    class Replaced(ToolCallResult):
        def to_llm_message(self, extra_metadata=None, supports_vision=True):
            if extra_metadata:
                extra_metadata = {_KEY: feedback._OLD_LABEL}
            return super().to_llm_message(extra_metadata, supports_vision)

    kind, columns, error, *_ = _CASES[1]
    item = _table(kind, columns, error=error)
    req, _ = _query(item)
    args = req["id"], item["tool_name"], Result(**deepcopy(item["result"]))
    original = ToolCallResult(*args)
    assert feedback.trial(req, original, mode=mode) is not None
    assert feedback.trial(req, Replaced(*args), mode=mode) is None
