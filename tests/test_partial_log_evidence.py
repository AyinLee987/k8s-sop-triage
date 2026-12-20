"""A missing previous instance must not become a complete order or severity count."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from test_charge_capture import _case, _change, _page_body
from test_log_level_capture import HIGH, LOW, source
from test_log_observer import fetch_pod_logs, sample

from triage import charge_capture, log_level_capture, log_observer, series_receipt


@pytest.fixture(params=("payment", "levels"))
def positive(request):
    if request.param == "payment":
        case = _case()
        capture = charge_capture
        body = _page_body(case)
        expected = {"check": "current_payment_entries", "hidden_entries": 2}
    else:
        *case, body = source(HIGH, LOW, LOW)
        capture = log_level_capture
        expected = {"check": "current_alerts", "hidden_alerts": 1}
    case[-1][0] = (True, ("failed", 0, False, 1))
    return capture, case, body, {"previous": "failed", **expected}


@pytest.mark.parametrize("reverse", [False, True])
def test_partial_is_explicit_positive_only_and_never_enough_for_a_series(positive, reverse):
    capture, case, body, expected = positive
    if reverse:
        case[-1].reverse()
    before = deepcopy(case)
    with pytest.raises(ValueError):
        capture.measure(*case)
    data = capture.measure(*case, current_evidence=True)
    assert "counts" not in data and "levels" not in data
    info = capture.finish(data, case[1], body)
    assert info == expected and case == before
    text = log_observer.describe(info)
    assert "当前" in text and "历史未知" in text and "private" not in text
    with pytest.raises(ValueError):
        series_receipt._assess(info, 7)
    with pytest.raises(ValueError):
        capture.finish(data, case[1], body.replace("before filtering: ", "before filtering: 9"))
    with pytest.raises(ValueError):
        capture.finish(data, case[1], "changed " + body)


@pytest.mark.parametrize(
    "failure",
    [
        ("failed", 0, False, None),
        ("failed", 0, False, True),
        ("failed", 0, False, 0),
        ("failed", 1, False, 1),
        ("failed", 0, True, 1),
        ("unknown", 0, False, 2),
        ("read", 0, False, 1),
        None,
    ],
)
def test_only_integer_nonzero_exit_with_no_usable_rows(positive, failure):
    capture, case, _, _ = positive
    case[-1][0] = (True, failure)
    with pytest.raises(ValueError):
        capture.measure(*case, current_evidence=True)


@pytest.mark.parametrize("bad", ["missing", "duplicate", "current", "short", "mixed", "mislabeled"])
def test_the_current_read_must_stand_on_its_own(positive, bad):
    capture, case, _, _ = positive
    rows, _, _, _, reads = case
    if bad == "missing":
        reads.pop()
    elif bad == "duplicate":
        reads[0] = reads[1]
    elif bad == "current":
        reads[1] = (False, ("failed", len(rows), False, 1))
    elif bad == "short":
        reads[1] = (False, ("read", len(rows) - 1, False, 0))
    elif bad == "mixed":
        reads[1] = (False, ("read", len(rows), True, 0))
    else:
        rows[0].container = "another/server"
    with pytest.raises(ValueError):
        capture.measure(*case, current_evidence=True)


@pytest.mark.parametrize("kind", ["no_hidden", "visible_only", "clock", "unknown", "none"])
def test_no_partial_negative_or_uncertain_results(kind):
    if kind in ("unknown", "none"):
        *case, _ = source('{"level":"error","level":"info"}' if kind == "unknown" else LOW, HIGH)
        capture = log_level_capture
    else:
        case = _case("NNCC", limit=5 if kind == "no_hidden" else 3)
        capture = charge_capture
        if kind == "clock":
            case = _case("CNNC", limit=3)
            _change(case[0][1], time=case[2][1])
    case[-1][0] = (True, ("failed", 0, False, 1))
    assert capture.measure(*case, current_evidence=True) is None


@pytest.mark.parametrize(
    "flags",
    [
        {},
        {"cart_pairs": True},
        {"excluded_events": True},
        {"payment_entries": True, "omitted_levels": True},
        {"payment_entries": 1},
    ],
)
def test_invalid_combinations_cannot_retry_or_change_the_tool(flags):
    tool, params, _ = sample()
    with patch.object(log_observer, "_local", side_effect=AssertionError) as local:
        answer, note = log_observer.profile(fetch_pod_logs, tool, params, current_evidence=True, **flags)
    assert answer is params.result and note is None
    assert params.calls == 1 and tool._fetch_kubectl_logs.call_count == 2
    local.assert_not_called()
