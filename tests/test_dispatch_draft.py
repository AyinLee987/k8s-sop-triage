"""Build pending copies only. No lookup, execution or external patch payload."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_query import query
from test_log_arguments import FIXED
from test_log_arguments import broken as log_text
from test_log_filter_dispatch import _batch, _request
from test_query_arguments import broken
from test_table_columns import _REPAIRED, _service
from test_table_dispatch import _prefix, _reduced

from triage import dispatch_arguments, dispatch_draft, dispatch_review


def _single(prefix):
    before = deepcopy(prefix)
    draft = dispatch_draft.prepare(prefix)
    assert before == prefix and draft.state == "ready" and draft.positions == (1,)
    assert draft.summary() == {"state": "ready", "positions": [1]}
    result = deepcopy(draft.message)
    text = result["tool_calls"][0]["function"].pop("arguments")
    pending = deepcopy(prefix[-1])
    original = pending["tool_calls"][0]["function"].pop("arguments")
    assert original != text and pending == result
    assert dispatch_draft.prepare([*prefix[:-1], draft.message]) == dispatch_draft.Draft("unchanged")
    return text


@pytest.mark.parametrize(
    "name,raw",
    [
        ("fetch_pod_logs", log_text(FIXED, "start_time")),
        ("fetch_pod_logs", log_text()),
        ("kubernetes_tabular_query", broken()),
        ("kubernetes_jq_query", broken("jq")),
    ],
)
def test_only_two_quotes_added_even_with_newlines_and_spaced_separators(name, raw):
    text = " \r\n" + raw.replace(": ", ":\t").replace(", ", ",\n  ") + " \n"
    request = _request(1, text, name=name)
    repaired = _single([_batch(request)])
    error = dispatch_arguments.diagnose(request["function"])
    assert repaired == error.quoted and json.loads(repaired) == error.params
    with pytest.raises(json.JSONDecodeError) as exc:
        json.loads(text)
    p = next(i for i, (left, right) in enumerate(zip(text, repaired, strict=False)) if left != right)
    assert p <= exc.value.pos
    assert repaired[p] == '"'
    end = repaired.index('"', p + 1)
    assert text == repaired[:p] + repaired[p + 1 : end] + repaired[end + 1 :]


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("kind", ["table", "endpoint"])
def test_edits_preserve_escaped_keys_and_unrelated_bytes(first, kind):
    if kind == "table":
        prefix = _prefix([_service()], [_reduced()])
        field, after = "columns", _REPAIRED
    else:
        prefix = _prefix([_bad()], [query(SECOND)])
        field, after = "jq_expr", CORRECT
    fn = prefix[-1]["tool_calls"][0]["function"]
    source = json.loads(fn["arguments"])
    original = source.pop(field)
    parts = list(source.items())
    parts.insert(0 if first else len(parts), (field, original))
    escaped = f'"\\u{ord(field[0]):04x}{field[1:]}"'
    old = json.dumps(dict(parts), indent=3, separators=(",", " \t:  ")).replace(json.dumps(field), escaped)
    fn["arguments"] = old = " \n" + old.replace("boutique", r"\u0062outique") + "\r\n"
    assert _single(prefix) == old.replace(json.dumps(original), json.dumps(after))


def test_a_newly_revealed_sibling_alert_holds_the_entire_batch():
    # The second table's broken arguments initially suppress comparison of the first.
    prefix = _prefix([_service()], [_reduced(), _reduced()])
    fn = prefix[-1]["tool_calls"][1]["function"]
    fn["arguments"] = broken()
    (original,) = dispatch_review.plan(prefix).items
    assert original.summary["category"] == "arguments" and original.summary["position"] == 2
    changed = deepcopy(prefix)
    changed[-1]["tool_calls"][1]["function"]["arguments"] = dispatch_arguments.diagnose(fn).quoted
    (new,) = dispatch_review.plan(changed).items
    assert new.summary["category"] == "table_columns" and new.summary["position"] == 1
    assert dispatch_draft.prepare(prefix) == dispatch_draft.Draft("held")


@pytest.mark.parametrize("alter", ["field", "extra", "unchanged", "type", "duplicate"])
def test_invalid_or_overbroad_edits_do_not_produce_even_a_partial_message(monkeypatch, alter):
    prefix = _prefix([_service()], [_reduced()])
    review = dispatch_review.plan(prefix)
    (item,) = review.items
    if alter == "field":
        item.params["namespace"] = "other"
    elif alter == "extra":
        item.params["extra"] = None
    elif alter == "unchanged":
        item.params["columns"] = json.loads(prefix[-1]["tool_calls"][0]["function"]["arguments"])["columns"]
    elif alter == "type":
        item.params["columns"] = True
    else:
        fn = prefix[-1]["tool_calls"][0]["function"]
        fn["arguments"] = fn["arguments"].replace("{", '{"kind":"services",', 1)
    monkeypatch.setattr(dispatch_review, "plan", lambda messages, **kwargs: review)
    original = deepcopy(prefix)
    assert dispatch_draft.prepare(prefix) == dispatch_draft.Draft("held")
    assert original == prefix
