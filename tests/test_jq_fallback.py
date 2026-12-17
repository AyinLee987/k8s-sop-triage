"""Review-only syntax risk and separate verification against a single, bound compile diagnostic."""

import json
from copy import deepcopy

import pytest
from test_dispatch_outcomes import _checked
from test_endpoint_query import query
from test_table_dispatch import _prefix

from scripts import jq_compat_controls
from triage import dispatch_draft, dispatch_review, jq_fallback


def _error(expression):
    return jq_fallback._DIAGNOSTIC + "\n" + expression + "   \njq: 1 compile error"


@pytest.mark.parametrize("case", jq_compat_controls._CASES)
def test_known_synthetic_pairs_match_the_independent_grouping(case):
    pair = jq_compat_controls._expressions(case)
    assert jq_fallback.grouped(pair["plain"]) == pair["grouped"]
    assert jq_fallback.grouped(pair["grouped"]) is None
    prefix = _prefix([query(pair["plain"])])
    saved = deepcopy(prefix)
    assert not dispatch_review.plan(prefix).items
    (item,) = dispatch_review.plan(prefix, static_checks=True).items
    assert item.summary["reason"] == "jq_fallback" and item.summary["category"] == "query_static"
    assert item.summary["action"] == "verify" and not item.summary["prior"] and item.params is None
    assert "sample.test" not in json.dumps(item.summary)
    assert "版本" in item.summary["advice"] and "false" in item.summary["advice"]
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"
    assert prefix == saved


@pytest.mark.parametrize(
    "prefix,suffix",
    [
        ("{k: ", "}"),
        ("[.items[] | {k:\t", ", a:.elsewhere}]"),
        ('{a:{b:"//", "odd\\" key": ', "}, count: .n}"),
        ("{a: [ .items[] | {other, nested_key: ", "\n} ]}"),
    ],
)
def test_quoted_punctuation_and_utf8_keep_original_offsets(prefix, suffix):
    value = '.data["a.b//private-key"] // "中文,]}://\\"ok"'
    source = prefix + value + suffix
    assert jq_fallback.grouped(source) == prefix + "(" + value + ")" + suffix


@pytest.mark.parametrize(
    "text",
    [
        '.value // "outside"',
        '{a:(.value // "x")}',
        '{a: (.value) // "x"}',
        "{a: .x // .y}",
        '(.x // "x") | {k: .x}',
        '{x:"//"}',
        '"{k:.value // \\"fallback\\"}"',
        '{x: .a // "x" | tostring}',
        '{x: .a // "x", y:.b // "y"}',
        '{x:.a // "x"} // {}',
        '{x:.a //= "x"}',
        "{x:.a // 0}",
        "{x:.a // false}",
        '{x:.a // "a\\(.b)"}',
        '{x:.a // "n/a" # comment\n}',
        '{x: [.a // "s"]}',
        '{x:.a[] // "s"}',
        '{x:.a? // "s"}',
        '{x: .a[0] // "s"}',
        '{x:.a // "x"]',
        '{x:.a // "x"',
        '{x:.a // "x"}\x00',
        '{x:.a // "x"}#',
        '{x:.a // "x"}"unterminated',
        '{x:.a // "\\ud800"}',
        '{x:.a // "x"}' + " " * 8192,
        "[" * 65 + '{x:.a // "x"}' + "]" * 65,
        None,
        1,
        {},
    ],
)
def test_no_syntax_claim_outside_the_supported_field(text):
    assert jq_fallback.grouped(text) is None


_EXPR = jq_compat_controls._expressions("nested")["plain"]


@pytest.mark.parametrize(
    "change,expected",
    [
        (lambda e: e, "exact"),
        (lambda e: e.replace("\n", "\r\n"), "exact"),
        (lambda e: e.replace("owner", "wrong"), "category_only"),
        (lambda e: e.replace("unexpected //", "unexpected end"), "category_only"),
        (lambda e: e.replace("1 compile error", "2 compile errors"), "category_only"),
        (lambda e: e.replace("\n", "\nprivate\n", 1), "category_only"),
        (lambda e: e.replace("\n", "", 1), "category_only"),
        (lambda e: e.replace("\n", " ", 1), "category_only"),
        (lambda e: e.replace("\n", "\n" + _EXPR + "\n", 1), "category_only"),
    ],
)
def test_echoed_expression_and_complete_diagnostic_are_required_for_exact(change, expected):
    item = _checked(query(_EXPR, err=change(_error(_EXPR))))
    assert item["static_reason"] == "jq_fallback" and item["static_outcome"] == expected
    assert item["after"] == "jq_syntax"


def test_successful_execution_is_retained_in_the_denominator():
    row = _checked(query(_EXPR, [{"owner": "private-key"}]))
    assert row["static_outcome"] == "no_diagnostic" and row["after"] is None


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_literal_unicode_separators_inside_quoted_values_are_not_diagnostic_lines(separator):
    expression = '{k:.title // "a' + separator + 'b"}'
    assert jq_fallback.confirmed(expression, _error(expression))
    assert not jq_fallback.confirmed(expression, _error(expression.replace(separator, "")))


def test_extra_line_after_compiler_footer_is_not_a_verified_error_class():
    diagnostic = _error(_EXPR) + "\n\n"
    assert not jq_fallback.confirmed(_EXPR, diagnostic)
    item = _checked(query(_EXPR, err=diagnostic))
    assert item["static_outcome"] == "unverified" and item["after"] is None
