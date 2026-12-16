"""Structured level only. Business evidence is assessed separately."""

import json

import pytest

from triage import log_severity as level

ALERT = '{"severity":"warning","message":"private"}'
ORDINARY = '{"level":"info","message":"ERROR","http.resp.status":503,"error":"private"}'


@pytest.mark.parametrize("literal", ["WARN", "Warning", "ERROR", "critical", "fatal", "PANIC"])
@pytest.mark.parametrize("field", ["level", "severity"])
def test_occurrences_including_duplicates_and_uncertain_rows(literal, field):
    line = json.dumps({field: literal, "message": "private"})
    note = level.summarize(iter([line, line, ORDINARY, "private"]))
    assert note == {"alert": 2, "other": 1, "unknown": 1, "hint": True}


@pytest.mark.parametrize(
    "line",
    [
        "",
        "ERROR",
        "not-json",
        '{"message":"warn"}',
        '[{"level":"error"}]',
        '{"payload":{"level":"error"}}',
        '{"Severity":"WARNING"}',
        '{"level":"error","severity":"error"}',
        '{"level":"error"," LEVEL":"info"}',
        '{"level":"error","level":"info"}',
        '{"level":"error","message":{"x":1,"x":2}}',
        '{"severity": "WARN "}',
        '{"severity":"Error!"}',
        '{"severity":"İNFO"}',
        '{"severity":123}',
        '{"severity":false}',
        '{"level":["fatal"]}',
        '{"severity":NaN}',
        '{"level":"warning","bad":NaN}',
        ALERT + "\n",
        ALERT + "\n" + ALERT,
        ALERT + " " * level._MAX_LINE,
        '{"severity":"error","x":' + "[" * 5000 + "0" + "]" * 5000 + "}",
    ],
)
def test_malformed_ambiguous_or_oversize_rows_preserve_uncertainty(line):
    note = level.summarize([line, ORDINARY])
    assert note == {"alert": 0, "other": 1, "unknown": 1, "hint": None}


def test_severity_does_not_consult_business_fields_or_infer_health():
    rows = [json.dumps({"level": l}) for l in ("DEBUG", "trace", "NOTICE")]
    assert level.summarize([*rows, ORDINARY]) == {"alert": 0, "other": 4, "unknown": 0, "hint": False}


def test_empty_faulty_or_truncated_scan_cannot_report_a_partial_signal(monkeypatch):
    for lines in ([], [ALERT, None], ALERT, ALERT.encode(), {"severity": "ERROR"}):
        assert level.summarize(lines) is None
    monkeypatch.setattr(level, "_MAX_ROWS", 2)
    assert level.summarize([ALERT, ORDINARY, ""]) is None
    monkeypatch.setattr(level, "_MAX_CHARS", len(ALERT) + len(ORDINARY) - 1)
    assert level.summarize([ALERT, ORDINARY]) is None


@pytest.mark.parametrize("outer,inner", [("[", "]"), ('{"x":', "}")])
def test_depth_is_bounded_before_decoding_on_every_runtime(monkeypatch, outer, inner):
    def row(width):
        return '{"severity":"error","x":' + outer * width + "0" + inner * width + "}"

    assert level.summarize([row(level._MAX_DEPTH - 1)])["hint"] is True
    monkeypatch.setattr(level, "parse_object", lambda _: pytest.fail("oversize decoded"))
    for width in (level._MAX_DEPTH, level._MAX_DEPTH + 1, 1000):
        assert level.summarize([row(width)])["hint"] is None


def test_wide_arrays_and_escaped_body_brackets_do_not_count_as_nesting():
    row = json.dumps({"level": "warn", "payload": ['"\\[{{', '"}]\\"', "[", "\\"] * 80 + [{}] * 70})
    assert level.summarize([row])["hint"] is True
    prefix = row[:-1] + ',"nested":'
    assert level.summarize([prefix + "[" * 40 + "0" + "]" * 40 + "}"])["hint"] is None
