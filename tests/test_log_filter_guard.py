"""Synthetic requests for issue-time and local quote-repair checks. No log reads."""

import json
import re
from copy import deepcopy

import pytest
from test_log_arguments import FIXED, broken

from triage import log_filter_guard as guard

INCLUDE = "private-timeout|private-retry"
EXCLUDE = "PRIVATE-TIMEOUT|PRIVATE-RETRY"
CONFLICT = {**FIXED, "filter": INCLUDE, "exclude_filter": EXCLUDE}


def _warning(text, *, field=None):
    info = guard.inspect(text)
    assert isinstance(info, dict)
    assert info["action"] == "verify"
    assert info["source"] == ("quoted" if field else "sent")
    assert info["field"] == field
    before = deepcopy(info)
    note = guard.describe(info)
    assert info == before and re.search(r"[\u4e00-\u9fff]", note)
    rendered = json.dumps(info, ensure_ascii=False, allow_nan=False) + note
    for private in ("private-timeout", "private-retry", FIXED["pod_name"], FIXED["namespace"], "2025-"):
        assert private not in rendered.lower()
    assert not {"params", "arguments", "quoted", "request"} & info.keys()


@pytest.mark.parametrize(
    "inc,exc",
    [
        ("Error", "Error"),
        ("ERROR", "error"),
        ("network timeout|retry deadline", "timeout|retry"),
        ("abC|DEF|abc", "e|B|unused"),
        ("service=cart|url:/cart", "cart"),
        ("X" * 64, "x"),
        ("|".join(f"branch-{i}" for i in range(16)), "BRANCH"),
        (INCLUDE, EXCLUDE),
    ],
)
def test_all_inclusion_branches_are_vetoed_without_requiring_any_prior_page(inc, exc):
    params = {**FIXED, "filter": inc, "exclude_filter": exc}
    before = deepcopy(params)
    assert guard.classify(params) == "contradiction" and params == before
    _warning(json.dumps(params))


@pytest.mark.parametrize("field", ["filter", "exclude_filter", "start_time", "end_time"])
def test_a_single_recoverable_quote_error_cannot_make_contradictory_filters_useful(field):
    _warning(" \n" + broken(CONFLICT, field) + "\t", field=field)
    control = {**CONFLICT, "exclude_filter": "timeout"}
    assert guard.inspect(broken(control, field)) is None


@pytest.mark.parametrize(
    "inc,exc,state",
    [
        ("network timeout|retry deadline", "timeout", "possible"),
        ("cat", "catalog|catch", "possible"),
        ("a|b", "ab", "possible"),
        ("X|Y", " X|Y", "possible"),
        ("a:b|b:c", "a:b:c", "possible"),
        ("timeout", "", "one"),
        (None, "timeout", "one"),
        ("", None, "one"),
        ("^Error", "^Error", "opaque"),
        ("ERROR|", "error", "opaque"),
        ("error", "e||r", "opaque"),
        ("a", "a.*", "opaque"),
        ("[", "[", "opaque"),
        ("警告", "警告", "opaque"),
        ("x" * 65, "x", "opaque"),
        ("|".join(["x"] * 17), "x", "opaque"),
    ],
)
def test_possible_or_uninterpretable_queries_are_not_flagged(inc, exc, state):
    params = {**FIXED, "filter": inc, "exclude_filter": exc}
    assert guard.classify(params) == state
    assert guard.inspect(json.dumps(params)) is None


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "other"},
        {"pod_name": "foreign-pod"},
        {"start_time": FIXED["end_time"]},
        {"container": "server"},
        {"limit": True},
        {"filter": ["value"]},
        {"exclude_filter": "network\ntimeout"},
    ],
)
def test_a_damaged_or_unsupported_scope_cannot_support_a_warning(change):
    params = CONFLICT | change
    assert guard.classify(params) == "unsupported"
    assert guard.inspect(json.dumps(params)) is None


@pytest.mark.parametrize(
    "raw",
    [
        CONFLICT,
        json.dumps(CONFLICT).encode(),
        None,
        "null",
        "[]",
        '{"filter":"else",' + json.dumps(CONFLICT)[1:],
        broken(CONFLICT, replacement=""),
        broken(CONFLICT, "exclude_filter", replacement=" \n "),
        broken(CONFLICT, replacement="undefined"),
        broken(CONFLICT).replace(json.dumps(EXCLUDE), EXCLUDE),
        json.dumps(CONFLICT) + " trailing",
    ],
)
def test_malformed_or_missing_values_do_not_authorize_a_repair(raw):
    assert guard.inspect(raw) is None


def test_unknown_patterns_are_never_executed(monkeypatch):
    marker = "(private-regex+)+$"
    params = {**CONFLICT, "filter": marker, "exclude_filter": marker}
    compile_pattern = re._compile

    def check(pattern, flags):
        if isinstance(pattern, str) and "private-regex" in pattern:
            pytest.fail("compiled an input pattern")
        return compile_pattern(pattern, flags)

    monkeypatch.setattr(re, "_compile", check)
    assert guard.classify(params) == "opaque"
    assert guard.inspect(json.dumps(params)) is None
