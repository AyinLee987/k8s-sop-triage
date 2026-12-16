"""An include filter needs a top-level literal guaranteed for both cart quote failures."""

import pytest


def _accepts(value):
    from triage.cart_exclusion_retry import accepts_both

    return accepts_both(value)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "PING",
        "request error",
        "request complete|rpc error",
        "other|RpC ErRoR|complete",
        "a.[0-9]|msg:(warn|err)|failed to",
        "ShIpPiNg QuOtE: |(warn)",
        'api_v2-4:"WARN"|ping',
        "request complete|(warn|err)|get shipping",
        "rpc error|status.[0-9]",
        "x" * 1019 + "|ping",
        "ping|" + "x" * 1019,
    ],
)
def test_absent_filter_or_a_literal_alternative_guarantees_both(value):
    assert _accepts(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "request complete",
        "could not retrieve cart",
        "convert currency",
        "shipping cost",
        "quote: rpc error",
        "quote: rpc error|convert currency",
        "request errorfailed to",
        "request error failed to",
        "error: failed to get shipping quote",
        " request error",
        "request error ",
        " ping ",
        '"ping"',
        "pings",
        "request  error",
    ],
)
def test_one_branch_must_match_both_without_rewriting_or_joining_fields(value):
    assert _accepts(value) is False


@pytest.mark.parametrize(
    "value",
    [
        "(rpc error)",
        "msg:(warn|rpc error|err)",
        "other|(warn|rpc error|err)|complete",
        "(warn|rpc error|err)|convert currency",
        "[warn|rpc error|err]",
        "other|[x|rpc error|y]|complete",
        "p.ng",
        ".ping",
        "ping.",
        "[0-9]rpc error",
        "rpc error[0-9]",
        "rpc (error)",
        "rpc.error|(warn|err)",
    ],
)
def test_group_class_or_wildcard_branch_cannot_supply_literal_evidence(value):
    assert _accepts(value) is False


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "a||b",
        "()",
        "(warn|)",
        "(|err)",
        "(a||b)",
        "((warn))",
        "(warn|(err|info))",
        "(warn",
        "warn)",
        "(?i)warn",
        "(?:warn|err)",
        "(?=warn)",
        "^warn",
        "warn$",
        "warn*",
        "warn+",
        "warn?",
        "warn{1,2}",
        "[0-9]+",
        "[0-9",
        "0-9]",
        "[a-z]",
        "[0-8]",
        "[^0-9]",
        "[x|rpc error|y]",
        r"warn\|err",
        r"warn\.err",
        r"\d",
        "warn\\",
        "warn\n",
        "warn\r",
        "warn\t",
        "warn\x00",
        "warn\u2028",
        "ſhipping",
    ],
)
def test_invalid_syntax_anywhere_vetoes_even_a_valid_top_level_hit(bad):
    assert _accepts(bad + "|rpc error") is False
    assert _accepts("rpc error|" + bad) is False


@pytest.mark.parametrize(
    "value",
    [
        "x" * 1020 + "|ping",
        "ping|" + "x" * 1020,
        r"warn\|rpc error",
        r"rpc error\|warn",
        "ſhipping",
        "pİng",
        False,
        0,
        [],
        {},
        ["rpc error"],
        b"ping",
    ],
)
def test_length_escape_ascii_and_type_checks_precede_matching(value):
    assert _accepts(value) is False
