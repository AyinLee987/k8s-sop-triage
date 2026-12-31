"""Synthetic R351 events. No access to archive, labels or model responses."""

from datetime import datetime

import pytest

from scripts import endpoint_events as ep

POD = "cartservice-abc123456-z42ax"
TIME = "2024-01-02T00:00:00Z"
CLOCK = int(datetime.fromisoformat(TIME).timestamp())
MESSAGE = "Liveness probe failed: timeout"
EVENT = {
    "type": "Warning",
    "reason": "Unhealthy",
    "obj": POD,
    "msg": MESSAGE,
    "last": TIME,
}


def read(packet, *, since=None, query=None):
    raw = ep.inp.h.encode(packet)
    book = {}
    text = ep.inp.clean(raw, book)
    original = book.copy()
    answer = ep.events(raw, text, book, CLOCK, since, query=query)
    assert original == book
    assert POD not in str(answer) and TIME not in str(answer)
    return answer


def test_nested_repeated_events_are_records_not_occurrence_counts():
    item = {**EVENT, "count": 60}
    out = read(
        {"results": [[item, item]], "matches_found": 1, "total_items_processed": 200}
    )
    expected = {
        "service": "cartservice",
        "kind": "liveness",
        "age": "after",
        "visible": "whole",
    }
    assert out == {
        "rows": 2,
        "hits": [expected, expected],
        "unknown": 0,
        "clipped": False,
    }


@pytest.mark.parametrize("field", ["t", "time", "last", "lastTimestamp"])
@pytest.mark.parametrize(
    ("stamp", "age"),
    [
        ("2024-01-01T23:58:59Z", "older"),
        ("2024-01-01T23:59:00Z", "before"),
        ("2024-01-01T23:59:59.999Z", "before"),
        (TIME, "after"),
        ("2024-01-02T00:01:01+00:00", "after"),
        ("4m", "unknown"),
        ("2024-01-01T23:59:59", "unknown"),
        (None, "unknown"),
    ],
)
def test_age_is_an_envelope_and_boundaries_are_inclusive(field, stamp, age):
    item = {
        "object": "Pod/" + POD,
        "message": "Startup probe failed: test",
        field: stamp,
        "first": TIME,
    }
    record = read({"results": [item]}, since=CLOCK - 60)["hits"][0]
    assert record["age"] == age and record["kind"] == "startup"


def test_non_last_time_and_unverified_fallback_do_not_count_as_last():
    item = {"obj": POD, "msg": MESSAGE, "eventTime": TIME, "first": TIME}
    result = read(
        {"results": [item, EVENT]},
        query=".items[] | {t:(.lastTimestamp // .eventTime)}",
    )
    assert [x["age"] for x in result["hits"]] == ["unknown", "unknown"]
    assert read({"results": [item]})["hits"][0]["age"] == "unknown"


def test_event_name_is_not_a_pod_or_a_message_binding():
    out = read(
        {
            "results": [
                {"name": POD, "message": MESSAGE},
                {**EVENT, "kind": "Service"},
                {**EVENT, "obj": "Pod/othernamespace-abc123456-z42ax"},
                {**EVENT, "obj": "Service/" + POD},
                {**EVENT, "obj": POD + ".12345"},
                {"msg": "Pod/" + POD + " " + MESSAGE},
                {"obj": POD, "note": MESSAGE, "msg": "Back-off"},
                {"involvedObject": {"kind": "Pod", "name": POD}, "message": MESSAGE},
            ]
        }
    )
    assert out["rows"] == 8 and out["unknown"] == 6 and len(out["hits"]) == 1


def test_tabular_alignment_and_message_spaces():
    def row(a, b, c, d):
        return f"{a:<24}{b:<38}{c:<60}{d}"

    packet = {
        "count": 2,
        "header": row("TIME", "OBJ", "MSG", "COUNT"),
        "rows": [row(TIME, POD, "Readiness probe failed: refused", 30)],
    }
    out = read(packet)
    assert out["clipped"] and out["rows"] == 1
    assert out["hits"] == [
        {
            "service": "cartservice",
            "kind": "readiness",
            "age": "after",
            "visible": "whole",
        }
    ]
    packet["header"] = row("TIME", "NAME", "MSG", "COUNT")
    out = read(packet)
    assert not out["hits"] and out["unknown"] == 1


def test_formatted_jq_string_and_no_message_only_binding():
    rows = [
        f"{TIME} Warning Unhealthy Pod/{POD} x4 {MESSAGE}",
        f"{TIME} {MESSAGE} Pod/{POD}",
    ]
    out = read({"results": rows, "notes": ["truncated at limit"]})
    assert out["clipped"] and out["unknown"] == 1 and out["hits"][0]["age"] == "after"


def test_visibility_requires_evidence_in_one_fragment_of_one_record():
    pad = "long text " * 200
    head = {**EVENT, "pad": pad}
    tail = {"pad": pad, **EVENT}
    split = {"obj": POD, "pad": pad, "msg": MESSAGE}
    for row in [head, tail]:
        assert read({"results": [row]})["hits"][0]["visible"] == "key"
    assert read({"results": [split]})["hits"][0]["visible"] == "trimmed"
    assert read({"results": [head, EVENT, tail]})["hits"][1]["visible"] == "trimmed"
    masked = {**EVENT, "detail": "authorization"}
    assert read({"results": [masked]})["hits"][0]["visible"] == "masked"


def test_wrong_clean_response_fails_closed():
    with pytest.raises(ValueError):
        ep.events('{"results":[]}', "{}", {}, CLOCK)
