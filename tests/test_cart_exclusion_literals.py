"""Check the remaining literals against synthetic wire rows, independent of the planner."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_retry import sample
from test_cart_rpc_rejection import CONVERT, QUOTE, _pair

from triage import cart_exclusion_retry as retry
from triage import cart_feedback
from triage.frontend_events import RPC_CODES

_CODES = RPC_CODES.split("|")


def blocked(other, *, separator=None):
    """Only synthetic rows and literal alternatives. Never compile the query."""
    terms = other.lower().split("|")
    hits = 0
    for wrapper in (QUOTE, CONVERT):
        for code in _CODES:
            error, _ = _pair(wrapper.replace("Unavailable", code))
            for sep in (":", ": ") if separator is None else (separator,):
                line = json.dumps(error, separators=(",", sep)).lower()
                hits += any(t in line for t in terms)
    return hits


def check(other, *, preview):
    args, body = sample(exclude=f"health|PiNg|{other}")
    original = deepcopy(args)
    decision = retry.plan(args, body)
    choice, _ = cart_feedback._choice(args, body, retry=True)
    candidate = retry._candidate(args, body)
    if preview:
        assert decision["reason"] == "word_boundary" and decision["action"] == "preview"
        assert candidate == {**original, "exclude_filter": rf"health|\bPiNg\b|{other}"}
        assert choice == "ping"
    else:
        assert decision["reason"] == "other_exclusion" and decision["action"] == "review"
        assert candidate is None
        assert choice == "unpaired"
    assert args == original


@pytest.mark.parametrize(
    "other",
    [
        '"error"',
        '"request error"',
        'error"',
        '"error":',
        '"failed to get shipping quote:',
        '"Request ERRor',
        'rRoR":',
        RPC_CODES,
        "|".join(reversed(_CODES)).swapcase(),
        "|".join(code[-5:] for code in _CODES),
    ],
)
def test_one_or_several_alternatives_cover_all_error_lines(other):
    assert blocked(other) == 64
    check(other, preview=False)


@pytest.mark.parametrize("separator", [":", ": "])
@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("message", '"request error"', 32),
        ("severity", '"ERROR"', 32),
        ("error", '"failed to get shipping quote:', 32),
        ("error", '"failed to get shipping quote: failed to convert currency', 16),
    ],
)
def test_a_single_serialization_or_call_site_can_still_be_entirely_blind(separator, field, value, expected):
    other = f'"{field}"{separator}{value}'
    assert blocked(other, separator=separator) == expected
    assert blocked(other) == expected
    check(other, preview=False)


@pytest.mark.parametrize("remaining", _CODES)
def test_one_uncovered_code_does_not_prove_all_errors_would_be_lost(remaining):
    other = "|".join(code for code in _CODES if code != remaining)
    assert blocked(other) == 60
    check(other, preview=True)


@pytest.mark.parametrize(
    "other",
    [
        "probe|readyz|/ping",
        '"error message"',
        'request error"failed',
        '"request error""severity"',
        '"request error""failed to get shipping quote:',
        '"failed to get shipping quote:"',
        '"severity":  "error"',
        'desc "',
        "Unknown descx",
        'unknown"',
    ],
)
def test_no_cross_field_join_trimmed_literal_or_invented_description(other):
    assert blocked(other) == 0
    check(other, preview=True)
