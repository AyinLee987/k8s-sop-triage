import json
from datetime import UTC, datetime

import pytest

from scripts import window_notice_trial as trial
from triage import window_exposure

START = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp())
NOTICE = "env platform is either empty or invalid"


def text(label="request complete", ms=200, point=181, index=1):
    return json.dumps(
        {
            "message": label,
            "http.req.id": str(index),
            "session": "visitor",
            "http.req.path": "/",
            "http.req.method": "GET",
            "http.resp.status": 200,
            "http.resp.took_ms": ms,
            "timestamp": f"2026-01-01T00:00:00.{point:03}Z",
        }
    )


def filled(body):
    return trial.measure(body, START + 165)


@pytest.mark.parametrize("sep", ["\n", "\r\n"])
def test_classification_is_unchanged_with_fixed_complete_line(sep):
    body = sep.join(
        [text(), text(ms=180, point=180, index=2), text(ms=180, point=185, index=3)]
    )
    full = window_exposure.capture(*filled(NOTICE + sep + body))
    assert full == window_exposure.capture(*filled(body))
    assert full["nominal"]["requests"]["crossing"] == 1
    assert full["nominal"]["requests"]["uncertain"] == 1
    assert full["sensitivity"]["requests"]["uncertain"] == 2


@pytest.mark.parametrize(
    "extra",
    [
        NOTICE,
        NOTICE + "\r",
        " " + NOTICE + "\n",
        NOTICE + "!\n",
        NOTICE + "\nunknown\n",
        '{"message":"broken"',
        NOTICE + "\n" + '{"x":1,"x":2}',
        "x" * 65537,
    ],
)
def test_no_extra_text_is_accepted(extra):
    sample = filled(text())
    assert window_exposure.capture(*sample[:2], sample[2] + "\n" + extra) is None


def test_integer_integrity_still_checks_all_copies():
    data = filled("\n".join([text(), NOTICE, text(ms=200.0)]))
    assert (
        window_exposure.capture(*data)["nominal"]["requests"]["duration_unknown"] == 1
    )


def page(*lines):
    return {
        "frontend-local": "\n".join(
            "2026-01-01T00:00:00.400Z " + line for line in lines
        )
    }


def test_time_measurements_separate_errors_from_missing_starts():
    a = text("request started", point=1)
    b = text("request started", point=2, index=2)
    c = text("request started", point=10, index=4)
    d = text("request started", point=15, index=5)
    e = text("request started", point=99, index=6)
    g = page(
        a,
        b,
        b,
        c,
        d,
        e,
        NOTICE,
        text(ms=180),
        text(index=2),
        text(index=3),
        text(index=4, point=9),
        text(index=5, point=214),
        text(index=6, point=305),
    )

    def baseline(stats, rows, body):
        return None if NOTICE in body else window_exposure.capture(stats, rows, body)

    result = trial.inspect(g, START + 165, baseline)
    assert not result["original"] and result["fixed"] and result["blank"]
    assert result["groups"]["slow"]["counts"] == {
        "total": 6,
        "paired": 3,
        "compatible": 1,
        "wider": 2,
        "missing": 1,
        "multiple": 1,
        "not_ordered": 1,
        "shorter": 1,
        "longer": 1,
    }
    assert result["groups"]["slow"]["delay_ns"][-1] == 391000000
