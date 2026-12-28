"""No archive or credentials. Synthetic literal log labels and call matching."""

import csv
import json
from pathlib import Path

import pytest

from scripts import log_source_claims as s


def example(key="a", pod="front-123"):
    args = {"namespace": "boutique", "pod_name": pod}
    meta = {"tool_call_id": key, "tool_name": s.LOG}
    request = {"id": key, "function": {"name": s.LOG, "arguments": json.dumps(args)}}
    bar = "=" * 80
    body = "\n".join(
        [
            "ordinary log",
            bar,
            "LOG QUERY METADATA",
            bar,
            "Query Parameters:",
            f"- Pod: {pod}",
            "- Namespace: boutique",
            "Total logs found before filtering: 1",
            "Display: Showing all 1 filtered logs",
            bar,
        ]
    )
    return request, {
        "role": "tool",
        "tool_call_id": key,
        "content": s.tool_evidence._ECHO
        + json.dumps(args)
        + s.tool_evidence._END
        + s.tool_evidence._META
        + json.dumps(meta)
        + body,
    }


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("front-123", "front-456", "different"),
        ("boutique", "another", "different"),
        ("- Pod: front-123", "- Pod: front-2", "different"),
        ("- Namespace: boutique", "- Namespace: test", "different"),
        (
            "- Namespace: boutique",
            "- Namespace: boutique\n- Namespace: test",
            "unresolved",
        ),
        ("ordinary log", "Pod: other", "unresolved"),
        ("LOG QUERY METADATA", "missing", "unresolved"),
        ('"tool_call_id": "a"', '"tool_call_id": "b"', "unresolved"),
        (
            '"namespace": "boutique"',
            '"namespace": "boutique","namespace":"wrong"',
            "unresolved",
        ),
        ("ordinary log", "ordinary log with cartservice", "equal"),
        ("\n", "\r\n", "equal"),
    ],
)
def test_labels(before, after, expected):
    req, reply = example()
    reply["content"] = reply["content"].replace(
        before, after, -1 if before == "\n" else 1
    )
    assert s.compare(req, reply) == expected


def test_bad_request_and_failed_result_are_not_literal_conflicts():
    req, reply = example()
    req["function"]["arguments"] = "not valid"
    assert s.compare(req, reply) == "unresolved"
    assert s.compare(req, None) == "failed"
    assert s.compare(req, dict(reply, error="forbidden")) == "failed"


def test_attribution_by_id_and_visibility_after_return():
    x, a = example()
    y, b = example("b", "second")
    a["content"] = a["content"].replace("- Pod: front-123", "- Pod: third")
    history = [
        {"role": "assistant", "tool_calls": [x, y]},
        b,
        {"role": "assistant", "content": "wait"},
        a,
        {"role": "assistant", "content": "done"},
    ]
    assert s.receipts(history) == [(1, 3, "different"), (1, 2, "equal")]
    for extra in (a, dict(b, tool_call_id="x"), history[0]):
        with pytest.raises(ValueError):
            s.receipts(history + [extra])


def test_prose_never_exposes_other_fields():
    history = [
        {"role": "user", "content": "omit"},
        {
            "role": "assistant",
            "tool_calls": [{"id": "private"}],
            "reasoning_content": "omit",
        },
        {"role": "tool", "content": "omit"},
        {"role": "assistant", "content": "answer", "reasoning_content": "omit"},
    ]
    assert s.prose(history) == {"2": "answer"}


def test_public_totals():
    path = Path(__file__).resolve().parents[1] / "docs" / "LOG_SOURCE_CLAIMS.csv"
    with path.open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len({r["case"] for r in rows}) == 24
    for r in rows:
        assert sum(int(r[k]) for k in s.STATES) == int(r["log_calls"])
        assert (
            int(r["matched_claims"])
            <= int(r["claims"])
            <= int(r["visible"])
            <= int(r["turns"])
        )
        assert int(r["available_before_final"]) <= int(r["equal"])


def test_archive_errors_need_a_matching_response_and_identifier():
    req, reply = example()
    original = [{"role": "assistant", "tool_calls": [req]}, reply]
    entry = {
        "tool_call_id": "a",
        "tool_name": s.LOG,
        "result": {"status": "error", "error": "bad call"},
    }
    assert s.receipts(original, [entry]) == [(1, 2, "unresolved")]
    with pytest.raises(ValueError):
        s.receipts(original, [entry, entry])
    with pytest.raises(ValueError):
        s.receipts(original, [dict(entry, tool_call_id="x")])
    reply["content"] = (
        'tool_call_metadata={"tool_call_id":"a","tool_name":"fetch_pod_logs"}bad call: '
    )
    assert s.receipts(original, [entry]) == [(1, 2, "failed")]
