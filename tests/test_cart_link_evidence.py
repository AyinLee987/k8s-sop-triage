"""Identical synthetic receipts, separate 'a pair exists' and 'markers are unique' contracts."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_cart_decision_link import _rows, _step
from test_cart_gap_coach import STATUS

from triage import cart_batches, cart_decision, cart_focus

_DATE = "2026-01-02T14:"
_METHODS = ("single", "group", "batches", "decision")


def _first(clock="03:00", *, limit=6, targets=(0,), index=90):
    draft = SimpleNamespace(params={"filter": STATUS, "limit": limit})
    return _step(
        draft, index, [_rows(i)[-1] for i in targets], clock=(_DATE + clock + "Z") if clock else None
    )


def _plan(kind, h, issued=1):
    if kind == "single":
        return cart_focus.preview(h, issued, 1)
    if kind == "group":
        return cart_focus.group_preview(h, issued, events_only=True)
    if kind == "batches":
        return cart_batches.preview(h, issued, budget=1).batches[0]
    return cart_decision.preview(h, budget=1).queries[0]


def _read(kind, h, extra, *, issued=1, **kw):
    before = deepcopy((h, extra))
    if kind == "single":
        result = cart_focus.link(h, issued, 1, extra, **kw)
    elif kind == "group":
        result = cart_focus.link_group(h, issued, extra, events_only=True, **kw)
    elif kind == "batches":
        result = cart_batches.link(h, issued, extra, budget=1, **kw)
    else:
        result = cart_decision.link(h, extra, budget=1)
    assert (h, extra) == before
    assert "private" not in json.dumps(result)
    return result


def _found(kind, result):
    return bool(result and (kind == "single" or result["recovered"]))


@pytest.mark.parametrize("kind", _METHODS)
@pytest.mark.parametrize("pattern", ["ED", "SED", "EDD", "EED", "SSED", "DE"])
def test_unique_and_existence_contracts_are_explicit(kind, pattern):
    h = _first()
    markers = dict(zip("SED", _rows(0), strict=True))
    extra = _step(_plan(kind, h), 1, [markers[k] for k in pattern], clock=_DATE + "04:00Z")
    base = _read(kind, h, extra)
    unique = _read(kind, h, extra, require_unique=True) if kind != "decision" else base
    assert _found(kind, unique) == (pattern in ("ED", "SED"))
    if kind != "decision":
        assert base == _read(kind, h, extra, require_unique=False)
        assert _found(kind, base) == (pattern != "DE")
        if len(set(pattern)) == len(pattern):
            assert base == unique


@pytest.mark.parametrize("kind", ["group", "batches", "decision"])
def test_only_the_affected_target_is_ambiguous(kind):
    h = _first(targets=(0, 1, 2))
    _, e, d = _rows(0)
    extra = _step(_plan(kind, h), 1, [e, d, d, *_rows(1)], clock=_DATE + "04:00Z")
    result = _read(kind, h, extra, require_unique=True)
    assert [r["line"] for r in result["recovered"]] == [2]
    assert result["recovered"][0]["later"]["completion_line"] == 6
    if kind == "decision":
        assert result["conflict"] == [{"issued": 1, "line": 1}]
        assert result["pending"] == [{"issued": 1, "line": 3}]
    else:
        assert result["unresolved"] == ([1, 3] if kind == "group" else [1])
        assert [r["line"] for r in _read(kind, h, extra)["recovered"]] == [1, 2]
        if kind == "batches":
            assert result["pending"] == [3]


def test_duplicate_business_lines_do_not_count_as_repeated_request_markers():
    h = _first()
    s, e, d = _rows(0)
    debug = {**s, "message": "view user cart"}
    extra = _step(_plan("single", h), 1, [s, debug, debug, e, d], clock=_DATE + "04:00Z")
    assert _read("single", h, extra, require_unique=True)["later"]["error_line"] == 4


@pytest.mark.parametrize("kind", ["single", "group", "batches"])
@pytest.mark.parametrize("invalid", [1, None, "no"])
def test_the_new_option_never_converts_other_types_to_a_boolean(kind, invalid):
    h = _first()
    extra = _step(_plan(kind, h), 1, _rows(0), clock=_DATE + "04:00Z")
    assert _read(kind, h, extra, require_unique=invalid) is None
