"""Only count complete explanations for the literal 500 in a verified displayed row."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import page
from test_log_selection_observer import _history

from triage import decision_status as status

_ID = "deaf0011-aaaa-4777-9988-111111111111"
_HIT = _ID[:-3] + "500"
_TIME = "2026-05-01T01:02:03.500Z"


def line(stamp=_TIME, identifier=_ID, **extra):
    return json.dumps({"timestamp": stamp, "http.req.id": identifier, "message": "request started", **extra})


def sample(*texts, **changes):
    n = len(texts) or 1
    args, text = page(
        **{"limit": n, "available": n + 1, "include": "ERROR|500", "exclude": "unrelated", **changes}
    )
    body = "\n".join(texts or (line(),))
    return "success", (args, body + "\n" + text.split("\n", n)[-1])


def read(*pages):
    messages = _history(*pages, batch=len(pages))
    before = deepcopy(messages)
    assert status.collect(messages[:1]) == []
    proof = status.collect(messages)
    assert before == messages
    assert all(word not in repr(proof) for word in (_ID, _HIT, _TIME, "frontend", "500", "ERROR", "private"))
    return proof


def test_all_visible_hits_are_explained_and_unseen_rows_not_scored():
    clean = _TIME.replace("500", "420")
    mixed = sample(
        line(),
        line(clean, _HIT),
        line(clean, **{"http.resp.status": 200, "http.resp.took_ms": 1500, "message": "request complete"}),
        line(identifier=_HIT),
    )
    assert read(mixed) == [
        {
            "turn": 1,
            "issued": 1,
            "visible_from": 2,
            "shown": 4,
            "available": 5,
            "fields": {"timestamp": 1, "duration": 1, "request_id": 1, "multiple": 1},
        }
    ]


def test_one_bad_sibling_does_not_suppress_tied_evidence_or_reorder_ids():
    assert [r["issued"] for r in read(sample(), sample("not-json 500"), sample())] == [1, 3]
    history = _history(sample(), sample())
    late = history.pop(1)
    history.append(late)
    assert [r["visible_from"] for r in status.collect(history)] == [3, 3]
    assert not status.collect([*history, {"role": "assistant", "content": "ok"}])


@pytest.mark.parametrize(
    "row",
    [
        line(**{"http.resp.status": 500}),
        line(**{"http.resp.status": "500"}),
        line(**{"http.resp.status": 500.0}),
        line(message="request complete"),
        line(**{"http.resp.took_ms": 5e2}),
        line(**{"http.resp.took_ms": False}),
        line(stamp="500"),
        line(identifier="500"),
        line(message="500 in text"),
        line(message="error"),
        line(message="unrelated"),
        line(foo={"http.resp.status": 500}),
        line(**{"500": True}),
        line(foo="\n"),
        line().replace("500", r"\u003500"),
        line()[:-1] + ',"timestamp":"500"}',
        '{"http.req.id":5e2,"message":"500"}',
        line().replace("500", "420"),
        "plain text 500",
        "{}",
    ],
)
def test_any_unexplained_row_suppresses_the_entire_notice(row):
    assert read(sample(line(), row)) == []


@pytest.mark.parametrize(
    "params",
    [
        {"include": "500"},
        {"include": "error|50."},
        {"include": "500|500|error"},
        {"exclude": "500"},
        {"exclude": "u.*"},
    ],
)
def test_refuse_unverified_or_inconsistent_selection(params):
    assert not read(sample(**params))


@pytest.mark.parametrize(
    "damage",
    [
        "multi",
        "shown",
        "other",
        "wrong_ns",
        "missing",
        "echo",
        "channel",
        "name",
        "image",
        "state",
        "failed",
        "metadata",
        "clock",
    ],
)
def test_unsupported_scope_or_receipt_cannot_supply_a_field_count(damage):
    _, (args, text) = sample()
    if damage == "multi":
        text = text.replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found")
    elif damage == "shown":
        text = text.replace("Showing latest 1 of 2", "Showing latest 2 of 2")
    elif damage == "other":
        text = text.replace(args["pod_name"], "backend")
        args["pod_name"] = "backend"
    elif damage == "wrong_ns":
        args["namespace"] = "staging"
        text = text.replace("boutique", "staging")
    elif damage == "missing":
        del args["limit"]
    elif damage == "clock":
        args["start_time"] = "sometime"
    messages = _history(("success", (args, text)))
    reply = messages[-1]
    if damage == "echo":
        reply["content"] = reply["content"].replace("ERROR", "WARN", 1)
    elif damage == "channel":
        reply["data"] = "500"
    elif damage == "name":
        reply["name"] = "other"
    elif damage == "image":
        reply["images"] = ["other"]
    elif damage == "state":
        reply["status"] = "no_data"
    elif damage == "failed":
        reply["return_code"] = 1
    elif damage == "metadata":
        reply["content"] = reply["content"].replace("LOG QUERY METADATA", "stripped")
    assert status.collect(messages) == []
