"""Synthetic frontend pages. Check evidence on the selected raw lines before rendering line numbers."""

import json

import pytest

from triage import frontend_preview, log_preview, visible_failures

PARAMS = {"namespace": "boutique", "pod_name": "frontend-private-pod"}
ID, CODE, MS = "http.req.id", "http.resp.status", "http.resp.took_ms"


def _complete(req, code=200, elapsed=0, session="private-browser"):
    return {
        ID: req,
        CODE: code,
        MS: elapsed,
        "session": session,
        "message": "request complete",
        "http.req.method": "GET",
        "http.req.path": "/",
        "timestamp": "2026-01-02T14:01:00.042Z",
    }


def _error(req):
    return {
        ID: req,
        "session": "private-browser",
        "message": "request error",
        "http.req.method": "GET",
        "http.req.path": "/",
        "timestamp": "2026-01-02T14:01:00.041Z",
        "error": "synthetic detail",
        "severity": "error",
    }


def _filler():
    return [_complete(f"normal-{i}") for i in range(64)]


def _render(rows, sep="\n"):
    return sep.join(row if isinstance(row, str) else json.dumps(row) for row in rows)


def _selected(page, body):
    lines = body.splitlines(keepends=True)
    return "".join(lines[i] for i in page.indexes)


def _facts(body):
    failures = [obs for obs in visible_failures.current_page(body, PARAMS) if obs.status >= 500]
    return len(failures), sum(obs.error_line is not None for obs in failures)


def _shorter(page, body):
    assert isinstance(page, log_preview.Page)
    assert page.indexes == tuple(sorted(set(page.indexes)))
    assert page.count == len(body.splitlines())
    assert len(page.indexes) < page.count
    assert len(page.extract(body).encode()) < len(body.encode())


def test_guarded_can_create_a_pair_by_hiding_a_conflicting_completion():
    rows = _filler()
    rows[0] = _error("clash")
    rows[-1] = _complete("clash", 500, 5)
    rows[30] = _complete("clash", session="another-browser")
    body = _render(rows)
    old = log_preview.select(body, 2, "guarded")
    assert old.indexes == (0, 63)
    assert _facts(body) == (0, 0)
    assert _facts(_selected(old, body)) == (1, 1)

    page = frontend_preview.select(body, PARAMS, 2)
    assert {0, 30, 63} <= set(page.indexes)
    assert _facts(_selected(page, body)) == (0, 0)


@pytest.mark.parametrize("sep", ["\n", "\r\n"])
@pytest.mark.parametrize("limit", [1, 3, 10])
def test_keep_important_rows_together_and_allow_exact_expansion(sep, limit):
    rows = _filler()
    protected = {
        2: _error("paired"),
        7: _complete("paired", 502, 12),
        13: _complete("client-rejection", 404),
        19: _complete("slow", 200, 180),
        22: _complete("other-slow", 302, 181),
        24: _complete("no-detail", 500, 0),
        31: _error("dropped"),
        39: _error("orphan"),
        47: _complete("dropped"),
        50: {"message": "collector busy"},
        52: {"message": "collector busy"},
    }
    for i, event in protected.items():
        rows[i] = event
    body = _render(rows, sep)
    page = frontend_preview.select(body, PARAMS, limit)
    _shorter(page, body)
    assert set(protected) <= set(page.indexes)
    assert _facts(body) == _facts(_selected(page, body)) == (2, 1)
    lines = body.splitlines(keepends=True)
    preview = page.extract(body)
    for i in protected:
        assert f"{i + 1} {lines[i]}" in preview
    hidden = next(i for i in range(len(rows)) if i not in page.indexes)
    assert page.extract(body, hidden + 1, hidden + 1) == lines[hidden]
    assert page.extract(body, 1, len(rows)) == body
    with pytest.raises(ValueError):
        page.extract(body + "!", 1, 1)


@pytest.mark.parametrize(
    "event",
    [
        _complete("focus", 400),
        _complete("focus", 499),
        _complete("focus", 599),
        _complete("focus", 200, 180),
        _error("focus"),
        {ID: "focus", "message": "connection refused"},
    ],
)
def test_same_id_completions_are_protected_in_both_directions(event):
    rows = _filler()
    rows[10] = _complete("focus")
    rows[27] = event
    rows[45] = _complete("focus", session="other-private")
    body = _render(rows)
    page = frontend_preview.select(body, PARAMS, 1)
    assert {10, 27, 45} <= set(page.indexes)
    assert _facts(_selected(page, body)) == _facts(body)


@pytest.mark.parametrize(
    "signal",
    [
        "collector busy",
        "cannot process visa_electron",
        "connection refused",
        "deadline exceeded",
        "EmptyCartAsync called",
        "payment went through",
    ],
)
def test_keep_each_occurrence_of_a_signal(signal):
    rows = _filler()
    for i in (9, 21, 33):
        rows[i] = {"message": signal}
    body = _render(rows)
    page = frontend_preview.select(body, PARAMS, 2)
    _shorter(page, body)
    assert {9, 21, 33} <= set(page.indexes)


@pytest.mark.parametrize("paired", [True, False])
def test_hiding_an_ambiguous_key_cannot_manufacture_a_failure_or_pair(paired):
    rows = _filler()
    if paired:
        rows[0] = _error("clash")
    rows[-1] = _complete("clash", 500, 5)
    # The first ID vetoes a match. A last-key-wins decoder sees only the second.
    rows[30] = '{"http.req.id":"clash",' + json.dumps(_complete("unrelated"))[1:]
    body = _render(rows)
    old = log_preview.select(body, 2, "guarded")
    assert _facts(body) == (0, 0)
    assert _facts(_selected(old, body)) == (1, int(paired))
    page = frontend_preview.select(body, PARAMS, 2)
    assert page.extract(body) == body


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"namespace": "boutique"},
        {"pod_name": "frontend-private-pod"},
        {**PARAMS, "namespace": "other"},
        {**PARAMS, "pod_name": "cartservice-private-pod"},
        {**PARAMS, "pod_name": "frontend-shippingservice-private-pod"},
        {**PARAMS, "previous": True},
        {**PARAMS, "container": "log-shipper"},
        {**PARAMS, "all_containers": True},
        {**PARAMS, "end_time": "2025-01-02T14:01:00Z"},
    ],
)
def test_unsupported_source_retains_full_body(params):
    body = _render(_filler())
    assert frontend_preview.select(body, params, 3).extract(body) == body


@pytest.mark.parametrize(
    "foreign",
    [
        "frontend-other/server: " + json.dumps(_complete("other")),
        "frontend-private-pod/log-shipper: " + json.dumps(_complete("other")),
        "frontend-private-pod/server: frontend-other/server: " + json.dumps(_complete("other")),
        "- Container: other",
        "- Pod: frontend-other",
    ],
)
def test_conflicting_source_on_an_ordinary_line_cannot_disappear(foreign):
    rows = _filler()
    rows[27] = foreign
    body = _render(rows)
    assert frontend_preview.select(body, PARAMS, 3).extract(body) == body


def test_all_slow_or_already_short_pages_can_remain_unmodified():
    body = _render([_complete(str(i), elapsed=180) for i in range(64)])
    for limit in (1, 64, 128):
        assert frontend_preview.select(body, PARAMS, limit).extract(body) == body


@pytest.mark.parametrize("limit", [0, -1, True, 2.0, None])
def test_invalid_target_line_limit(limit):
    with pytest.raises(ValueError):
        frontend_preview.select(_render(_filler()), PARAMS, limit)


def test_prefixed_rows_are_retained_so_the_count_header_cannot_undercount():
    original = _render(_filler())
    prefix = PARAMS["pod_name"] + "/server: "
    body = "\n".join(prefix + line for line in original.splitlines())
    assert frontend_preview.select(body, PARAMS, 2).extract(body) == body


@pytest.mark.parametrize("source", [{"container_name": "other"}, {"pod": "other"}, {"namespace": "other"}])
def test_conflicting_structured_origin_vetoes_shortening(source):
    rows = _filler()
    rows[30].update(source)
    body = _render(rows)
    assert frontend_preview.select(body, PARAMS, 3).extract(body) == body


@pytest.mark.parametrize("hide", ["conflict", "detail", "completion"])
def test_independent_evidence_check_catches_a_bad_sampler(monkeypatch, hide):
    rows = _filler()
    rows[0] = _error("focus")
    rows[-1] = _complete("focus", 500, 5)
    if hide == "conflict":
        rows[30] = _complete("focus", session="another-browser")
    body = _render(rows)
    selected = {"conflict": {0, 63}, "detail": {1, 63}, "completion": {0, 62}}[hide]
    monkeypatch.setattr(frontend_preview, "_protected", lambda lines: selected)
    assert frontend_preview.select(body, PARAMS, 2).extract(body) == body


def test_excessively_large_body_is_left_untouched():
    rows = _filler()
    rows[30]["extra"] = "x" * (1024 * 1024)
    body = _render(rows)
    assert frontend_preview.select(body, PARAMS, 2).extract(body) == body
