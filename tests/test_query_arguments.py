"""Synthetic Kubernetes argument strings. Nothing here runs a query."""

import json

import pytest

_FILTER = "Error|CrashLoopBackOff"
_LABEL = "app=my-demo"


def _params(kind):
    params = {"kind": "pods", "namespace": "boutique", "field_selector": None, "label_selector": None}
    if kind == "table":
        return {**params, "columns": "N:.metadata.name", "filter_pattern": None}
    assert kind == "jq"
    return {**params, "jq_expr": ".metadata.name"}


def broken(kind="table", field=None, value=None):
    """One unquoted value in the same synthetic request as test_query_visibility._query."""
    if field is None:
        field = "filter_pattern" if kind == "table" else "label_selector"
    if value is None:
        value = _FILTER if field == "filter_pattern" else _LABEL
    raw = json.dumps(_params(kind) | {field: "__slot__"})
    return raw.replace('"__slot__"', value)


def _diagnose(kind, raw):
    from triage.query_arguments import diagnose

    return diagnose(kind, raw)


def _verify(kind, field, raw, expected):
    with pytest.raises(json.JSONDecodeError, match="Expecting value") as error:
        json.loads(raw)
    problem = _diagnose(kind, raw)
    assert problem is not None and problem.field == field
    assert problem.quoted == expected and problem.params == json.loads(expected)
    start = error.value.pos
    end = start + len(problem.params[field])
    assert expected == raw[:start] + '"' + raw[start:end] + '"' + raw[end:]
    assert _diagnose(kind, expected) is None
    for private in ("my-demo", "CrashLoopBackOff", "metadata.name", "private-param", "boutique", "pods"):
        assert private not in repr(problem)


@pytest.mark.parametrize(
    "value",
    [_FILTER, "_", "_Job-A9|Stopped|Retry_2", "Z" * 63, "|".join(f"Work-{n}" for n in range(8))],
)
def test_plain_table_filter_or_bounded_alternatives(value):
    expected = json.dumps(_params("table") | {"filter_pattern": value})
    _verify("table", "filter_pattern", broken(value=value), expected)


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize("value", [_LABEL, "kubernetes.io/service-name=front"])
def test_simple_and_qualified_equality_selectors(kind, value):
    expected = json.dumps(_params(kind) | {"label_selector": value})
    _verify(kind, "label_selector", broken(kind, "label_selector", value), expected)


@pytest.mark.parametrize(
    "kind,field,value",
    [
        ("table", "filter_pattern", _FILTER),
        ("table", "label_selector", _LABEL),
        ("jq", "label_selector", _LABEL),
    ],
)
def test_original_spacing_escapes_and_identical_text_in_another_field_survive(kind, field, value):
    params = _params(kind)
    params["field_selector"] = "metadata.name=private-param"
    params["jq_expr" if kind == "jq" else "columns"] = "private-param " + value + ' "label_selector": '
    # Put the damaged field first and preserve whitespace around the token.
    rest = json.dumps({k: v for k, v in params.items() if k != field}, indent=2, ensure_ascii=True)
    rest = rest.replace('"boutique"', r'"bout\u0069que"')
    prefix = ' \r\n{ \t"' + field + '"   :\n \t'
    suffix = " \r\n, " + rest[1:] + "\t\r\n"
    _verify(kind, field, prefix + value + suffix, prefix + json.dumps(value) + suffix)


def _reject_values(kind, field, values):
    for value in values:
        assert _diagnose(kind, broken(kind, field, value)) is None, (kind, field, value)


def test_no_filter_rewrite_for_missing_words_unbounded_lists_or_regex_syntax():
    _reject_values(
        "table",
        "filter_pattern",
        [
            "",
            "  ",
            "alpha|",
            "||beta",
            "a||b",
            "one| two",
            "a|2nd",
            "9abc",
            "-alpha",
            "a|-b",
            "a" * 64,
            "ok|" + "b" * 64,
            "|".join(["a"] * 9),
            "a.b",
            "a/b",
            "Ünicode",
            "a|失败",
            "x y",
            "x\ty",
            "err.*",
            "(Error|Bad)",
            "[abc]",
            "a,b",
            "app=frontend",
            "'bare'",
            r"bare\w",
            "a\nb",
            '"single',
            'double"',
        ],
    )


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_no_selector_rewrite_for_sets_multiple_requirements_or_ambiguous_operators(kind):
    _reject_values(
        kind,
        "label_selector",
        [
            "",
            " ",
            "app",
            "!app",
            "=value",
            "app=",
            "app==value",
            "app!=value",
            "a=b=c",
            "app in (one,two)",
            "a=b,c=d",
            "a =b",
            "a= b",
            "a=b c",
            "a\t=b",
            "a=b|c",
            "/service=value",
            "a/b/c=value",
            "app=值",
            "app='front'",
            "app=front:8080",
        ],
    )


@pytest.mark.parametrize("token", ["null", "TRUE", "false", "nil", "None", "UNDEFINED", "NaN", "Infinity"])
def test_placeholders_are_not_filter_words_even_inside_alternatives(token):
    _reject_values("table", "filter_pattern", [token, "first|" + token, "first|" + token + "|last"])


def test_missing_close_delimiter_after_a_json_literal_is_not_an_expecting_value_failure():
    # These are lexical matches for bare words, but the JSON parser already consumed a literal.
    _reject_values("table", "filter_pattern", ["nullX", "true-error", "false|ok", "NaN-tag", "InfinityTag"])
    _reject_values("jq", "label_selector", ["null=front", "true-key=value"])


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_any_complete_json_even_with_an_invalid_schema_is_left_alone(kind):
    for value in (None, False, 1, 1.1, {}, [], "", "null", _LABEL, _FILTER):
        raw = broken(kind, value=json.dumps(value))
        assert _diagnose(kind, raw) is None
    assert _diagnose(kind, json.dumps(_params(kind))) is None


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_other_slots_including_projection_and_scope_are_never_repaired(kind):
    for field in ("kind", "namespace", "field_selector", "jq_expr", "columns", "extra"):
        value = {"namespace": "boutique", "kind": "pods", "field_selector": "app=my-demo"}.get(field, "Word")
        assert _diagnose(kind, broken(kind, field, value)) is None, field
    if kind == "jq":
        assert _diagnose(kind, broken(kind, "filter_pattern")) is None


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_require_one_unique_flat_schema_and_no_second_defect(kind):
    raw = broken(kind)
    field = "filter_pattern" if kind == "table" else "label_selector"
    projection = '"N:.metadata.name"' if kind == "table" else '".metadata.name"'
    for damaged in [
        raw.replace('"boutique"', '"another"'),
        raw.replace('"boutique"', "null"),
        raw.replace('"pods"', '""'),
        raw.replace('"pods"', "null"),
        raw.replace('"pods"', '"  "'),
        raw.replace(projection, '""'),
        raw.replace(projection, '"  "'),
        raw.replace(projection, "false"),
        raw.replace('"field_selector": null', '"field_selector": []'),
        raw.replace('"field_selector": null, ', ""),
        raw.replace('"field_selector": null', '"unknown": null'),
        raw.replace('"field_selector": null', '"field_selector": other'),
        raw.replace('"boutique"', "boutique"),
        raw.replace("{", '{"extra":null,'),
        raw.replace("{", '{"kind":"pods",'),
        raw.replace("{", r'{"na\u006despace":"boutique",'),
        raw.replace("{", '{"' + field + '":"first",'),
        raw[:-1] + ', "' + field + '": null}',
        raw[:-1] + ",}",
        raw[:-1],
        raw + "{}",
        "[" + raw + "]",
        '{"nested":' + raw + "}",
    ]:
        assert _diagnose(kind, damaged) is None, damaged


def test_no_cross_kind_or_non_string_repair():
    for kind, raw in [
        ("table", broken("jq")),
        ("jq", broken("table", "label_selector")),
        ("other", broken()),
        ("table", None),
        ("table", _params("table")),
        ("jq", broken("jq").encode()),
        ("table", "[" * 2000 + broken() + "]" * 2000),
    ]:
        assert _diagnose(kind, raw) is None
