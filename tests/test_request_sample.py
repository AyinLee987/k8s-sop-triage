"""In-memory frontend completions and synthetic tool pages only."""

import json
from types import SimpleNamespace

import pytest
from test_frontend_failures import done, trace

from triage import remediate, sample_match, symptom_scope
from triage.frontend_failures import visible_log_pages
from triage.request_sample import completion, completions, page_completions
from triage.trajectory import normalize

POD = "frontend-abc"
ROW = done(1, 123456789, **{"http.req.id": "r1", "http.resp.took_ms": 212})
LINE = json.dumps(ROW)


def test_monitor_never_guesses_a_tool_prefix():
    prefixed = POD + "/server: " + LINE
    expected = [("r1", completion(ROW))]
    assert list(completions(prefixed)) == []
    assert list(completions(prefixed, pod=POD)) == expected
    assert list(completions(LINE, pod=POD)) == list(completions(LINE)) == expected


@pytest.mark.parametrize(
    "prefix",
    [
        "frontend-abc/log-shipper: ",
        "frontend-abc/server:",
        "frontend-abc2/server: ",
        "frontend-abc/server: frontend-abc/server: ",
        "other/server: ",
        "2026-01-01T00:00:00Z ",
    ],
)
def test_wrong_or_unverified_prefix_cannot_supply_a_completion(prefix):
    assert not list(completions(prefix + LINE, pod=POD))


@pytest.mark.parametrize("history", ["messages", "conversation_history"])
def test_page_uses_exact_requested_pod_even_with_reordered_metadata(history):
    other = "frontend-xyz"
    rows = [POD + "/server: " + LINE, other + "/server: " + LINE.replace('"r1"', '"r2"')]
    raw = trace(rows, rows)
    raw["tool_calls"].reverse()
    request = raw["messages"][2]["tool_calls"][0]["function"]
    request["arguments"] = {"namespace": "boutique", "pod_name": other}
    raw[history] = raw.pop("messages")
    _, events, valid = normalize(raw)
    assert valid
    pages = {
        e["call"]: [req for req, _ in page_completions(raw, e, body)]
        for e, body, _ in visible_log_pages(raw, events, ("frontend",))
    }
    assert pages == {1: ["r2"], 2: ["r1"]}
    assert POD not in json.dumps(events)


def test_duplicate_messages_or_ids_never_select_a_winner_or_nested_id():
    line = (
        '{"message":"request complete","message":"request error","http.req.id":"r1",'
        '"http.req.id":"r2","http.req.id":"r1","http.req.id":[],"http.req.id":" ",'
        '"metadata":{"http.req.id":"nested"}}'
    )
    expected = [("r1", None), ("r2", None)]
    assert list(completions(line)) == expected
    assert list(completions(POD + "/server: " + line, pod=POD)) == expected
    assert not list(completions("frontend-other/server: " + line, pod=POD))


@pytest.mark.parametrize(
    "line",
    [
        '{"metadata":{"message":"request complete"},"http.req.id":"r1","http.req.id":"r2"}',
        '{"message":"request complete","metadata":{"http.req.id":"r1","http.req.id":"r2"}}',
        '{"message":"request complete","http.req.id":"r1","http.req.id":"r2"',
        '{"message":"request complete","http.req.id":"r1","field":NaN}',
        '[["message","request complete"],["http.req.id","r1"]]',
    ],
)
def test_no_partial_recovery_from_unrelated_or_invalid_json(line):
    assert not list(completions(line))


@pytest.mark.parametrize("extra", ['"x":1,"x":2', '"meta":{"x":1,"x":2}'])
def test_strict_parser_does_not_hide_a_conflicting_monitor_duplicate(extra):
    later = json.dumps({**ROW, "timestamp": "2026-01-01T00:00:01.123456789Z"})
    duplicate = "{" + extra + "," + later[1:]
    body = LINE + "\n" + duplicate
    assert list(completions(body)) == [("r1", completion(ROW)), ("r1", None)]
    logs = SimpleNamespace(_run=lambda *_: SimpleNamespace(ok=True, stdout=body))
    stats, sample = sample_match.observe(logs, "start", min_seconds=0, max_seconds=0)
    assert stats["invalid_requests"] == stats["requests"] == 1
    assert stats["observation_error"] == "invalid_request_complete" and sample is None
    assert stats["duplicate_requests"] == 0 and not stats["resolved"]

    # Replay a historical poll where the collector kept the first completion.
    # The independent identity check must still withdraw its conflicting duplicate.
    previous = {
        k: v for k, v in stats.items()
        if k not in ("observation_error", "summary_revision", "traffic_scope", "observation_revision")
    }
    previous.update(duplicate_requests=1, invalid_requests=0)
    historical = sample_match.Sample(previous, remediate._window(LINE)[0], body)
    assert historical.classify("r1", completion(ROW), previous["requests"]) == "unknown"


def test_prefixed_page_matches_then_retracts_when_a_second_page_has_ambiguous_ids():
    logs = SimpleNamespace(_run=lambda *_: SimpleNamespace(ok=True, stdout=LINE))
    stats, sample = sample_match.observe(logs, "start", min_seconds=0, max_seconds=0)
    prompt = symptom_scope.MARKER + remediate.describe(stats)
    page = [POD + "/server: " + LINE]
    conflict = [POD + '/server: {"message":"request complete","http.req.id":"r1","http.req.id":"r2"}']

    def view(*pages):
        raw = trace(*pages)
        raw["messages"].insert(0, {"role": "user", "content": prompt})
        raw["before"] = stats
        return sample_match.inspect(raw, sample)

    assert view(page)["matched"] == 1
    later = view(page, conflict)
    assert later["matched"] == 0 and later["unknown"] == 1
    assert POD not in json.dumps(later)
