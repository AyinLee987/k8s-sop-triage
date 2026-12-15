"""A preview deliberately preserves less evidence than the full local log."""

import json

import pytest

from scripts.log_preview_eval import compare
from triage import log_preview as preview
from triage import trajectory


def text(i):
    return json.dumps({"time": i, "message": "diagnostic text " + ("a" * 64)}) + "\n"


def line(i, message="request complete", status=200, ms=200):
    return (
        json.dumps(
            {
                "message": message,
                "http.req.id": str(i),
                "http.resp.status": status,
                "http.resp.took_ms": ms,
                "http.req.path": "/cart/checkout",
            }
        )
        + "\n"
    )


def footer():
    bound = "=" * 80
    return (
        "\n\n"
        + bound
        + "\nLOG QUERY METADATA\n"
        + bound
        + "\nTotal logs found before filtering: 40\n"
        + ("Exclude filter: 'connection refused'\nDisplay: Showing all 40 filtered logs\n" + bound)
    )


def test_exact_lookup_and_full_page_fingerprint():
    lines = [text(i).replace("\n", "\r\n") for i in range(36)]
    body = "".join(lines)
    for policy in preview.POLICIES:
        page = preview.select(body, 7, policy)
        assert len(page.indexes) == 7 and len(set(page.indexes)) == 7
        assert page.extract(body, 3, 6) == "".join(lines[2:6])
        assert page.extract(body, 1, 36) == body
        assert page.extract(body).startswith("[sample")
        with pytest.raises(ValueError):
            page.extract(body + " ", 1, 36)
        for start, end in [(0, 2), (1, None), (10, 37), (True, 2), (8, 6)]:
            with pytest.raises(ValueError):
                page.extract(body, start, end)
        assert preview.select(body, 40, policy).extract(body) == body
    assert preview.select("x\ny", 1).extract("x\ny") == "x\ny"


def test_guard_falls_back_when_a_request_pair_is_split():
    lines = [text(i) for i in range(60)]
    lines[8] = line(5, "request error")
    lines[25] = line(5, status=503)
    body = "".join(lines)
    assert compare(body, 2, "tail")["lost_pairs"] == 1
    assert compare(body, 2, "guarded")["shortened"] == 0
    assert not preview.failed_pairs([line(1, "request error"), line(2, status=500)])


def test_returned_line_counts_do_not_use_the_selected_rows():
    body = "".join([line(i, ms=i * 10) for i in range(51)] + [line(5, ms=True)])
    shown = preview.select(body, 5, "guarded").extract(body)
    counts = preview.observations(body.splitlines())
    assert json.loads(shown.splitlines()[1].split("] ", 1)[1]) == counts
    assert counts == {
        "slow_180ms_lines": 33,
        "completed_lines": 52,
        "checkout_p50_ms": 250,
        "checkout_timed_lines": 51,
        "invalid_latency": 1,
    }
    assert "http.req.id" not in shown.splitlines()[1]
    assert compare(body, 5, "guarded")["lost_slow"] > 0


def test_unknown_footer_and_filter_text_never_count_as_an_observation():
    body = "".join(text(i) for i in range(40)).rstrip()
    original = body + footer()
    assert preview.split_output(original) == (body, footer())
    ambiguous = original + footer()
    assert preview.split_output(ambiguous) == (ambiguous, "")
    event = {"tool": "fetch_pod_logs", "status": "success"}
    trajectory._features(event, {}, original, {})
    assert event["signals"] == []
    result = compare(original, 10, "tail")
    assert result["metadata_bytes"] == len(footer().encode())
    assert result["preview_bytes"] == len(preview.select(body, 10, "tail").extract(body).encode()) + len(
        footer().encode()
    )
    assert result["with_signal"] == 0


def test_no_reviewer_signals_lost_when_preview_is_guarded():
    lines = [text(i) for i in range(60)]
    lines[19] = "connection refused\n"
    original = "".join(lines)
    assert compare(original, 3, "ends")["missing"] == ["connection_refused"]
    assert compare(original, 3, "guarded")["missing"] == []
    assert preview.select(original, 2, "guarded").extract(original) == original
