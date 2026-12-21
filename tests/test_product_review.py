"""Independent, synthetic page/log joins. No HTTP client or cluster access."""

import json

import pytest
from test_product_page import DEFAULT_PRODUCT, PRODUCTS, REQUEST, SESSION, page

from triage.product_review import MAX_BYTES, review

BODY = page(SESSION, ()).encode()
OTHER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_SESSION = "b05e0001-4444-4444-8444-444444444444"
PRIVATE = "private-rpc-description"
LIST = f"rpc error: code = Unavailable desc = {PRIVATE}"
DETAIL = (
    f"failed to get recommended product info (#{PRODUCTS[0]}): rpc error: code = NotFound desc = {PRIVATE}"
)


def events(body=BODY, error=LIST):
    common = {
        "http.req.id": REQUEST,
        "session": SESSION,
        "http.req.path": "/product/" + DEFAULT_PRODUCT,
        "http.req.method": "GET",
        "severity": "debug",
    }
    rows = [
        {**common, "message": "request started", "timestamp": "2025-03-01T01:02:03.998Z"},
        {
            **common,
            "message": "serving product page",
            "timestamp": "2025-03-01T01:02:03.999999998Z",
            "id": DEFAULT_PRODUCT,
        },
    ]
    if error is not None:
        rows.append(
            {
                **common,
                "severity": "warning",
                "message": "failed to get product recommendations",
                "timestamp": "2025-03-01T01:02:03.999999999Z",
                "error": error,
            }
        )
    rows.append(
        {
            **common,
            "message": "request complete",
            "timestamp": "2025-03-01T01:02:04.000000001Z",
            "http.resp.bytes": len(body),
            "http.resp.status": 200,
            "http.resp.took_ms": 2,
        }
    )
    return rows


def log_bytes(rows):
    return "\n".join(map(json.dumps, rows)).encode()


def check(rows=None, **changes):
    params = {
        "http_status": 200,
        "body": BODY,
        "logs": log_bytes(events() if rows is None else rows),
        "session": SESSION,
        "expected_cards": 4,
    }
    return review(**{**params, **changes})


def unverified(result):
    assert (result.status, result.reason, result.visible_cards) == ("violation", "count_mismatch", 0)
    assert (result.stage, result.warning_line, result.rpc_code) == ("unverified", None, None)


@pytest.mark.parametrize(
    "error,stage,code", [(LIST, "list_rpc", "Unavailable"), (DETAIL, "detail_rpc", "NotFound")]
)
def test_match_only_the_page_request_and_cite_the_original_line(error, stage, code):
    rows = events(error=error)
    foreign = {**rows[2], "http.req.id": OTHER_ID, "error": DETAIL if error == LIST else LIST}
    logs = b"\n" + log_bytes([rows[0], foreign, rows[1]]) + b"\n\n" + log_bytes(rows[2:]) + b"\n"
    result = check(logs=logs)
    assert (result.status, result.reason, result.visible_cards) == ("violation", "count_mismatch", 0)
    assert (result.stage, result.warning_line, result.rpc_code) == (stage, 6, code)


@pytest.mark.parametrize("products,status", [((), "violation"), (PRODUCTS, "ok")])
def test_no_warning_is_scoped_to_one_complete_request(products, status):
    body = page(SESSION, products).encode()
    rows = events(body, error=None)
    rows.insert(2, {**events()[2], "http.req.id": OTHER_ID})
    result = check(rows, body=body)
    assert (result.status, result.stage) == (status, "no_warning_observed")
    assert result.warning_line is result.rpc_code is None


@pytest.mark.parametrize("products,status", [(PRODUCTS, "ok"), (PRODUCTS[:1], "violation")])
@pytest.mark.parametrize("error", [LIST, DETAIL, PRIVATE])
def test_cards_contradict_the_warning_before_attributing_any_rpc(products, status, error):
    body = page(SESSION, products).encode()
    result = check(events(body, error), body=body)
    assert (result.stage, result.warning_line, result.rpc_code) == ("conflict", 3, None)
    assert (result.status, result.visible_cards) == (status, len(products))


@pytest.mark.parametrize(
    "error",
    [
        PRIVATE,
        {"error": LIST},
        "nested: " + LIST,
        LIST + "\n" + DETAIL,
        LIST.replace("Unavailable", "OK"),
        LIST.replace("Unavailable", "Invented"),
        DETAIL.replace(PRODUCTS[0], "x"),
        DETAIL.replace("#", ""),
    ],
)
def test_do_not_search_unrecognized_warning_text_for_embedded_rpc_signatures(error):
    result = check(events(error=error))
    assert (result.stage, result.warning_line, result.rpc_code) == ("unrecognized", 3, None)


@pytest.mark.parametrize(
    "field,value",
    [
        ("session", OTHER_SESSION),
        ("http.req.method", "POST"),
        ("http.req.path", "/product/" + PRODUCTS[0]),
        ("http.req.path", "/product/" + DEFAULT_PRODUCT + "?preview=1"),
        ("container", "sidecar"),
        ("container_name", "other"),
    ],
)
def test_any_row_with_the_right_request_id_but_wrong_identity_breaks_the_join(field, value):
    for index in range(4):
        rows = events()
        rows[index][field] = value
        unverified(check(rows))


@pytest.mark.parametrize(
    "change,stage",
    [
        ({}, "unverified"),
        ({"session": OTHER_SESSION}, "no_warning_observed"),
        ({"http.req.path": "/cart"}, "no_warning_observed"),
    ],
)
def test_warning_without_request_id_is_ambiguous_only_in_the_same_session_and_path(change, stage):
    rows = events()
    del rows[2]["http.req.id"]
    rows[2].update(change)
    result = check(rows)
    assert (result.stage, result.warning_line, result.rpc_code) == (stage, None, None)


def test_foreign_request_or_served_product_cannot_substitute_for_the_target():
    unverified(check(body=page(SESSION, (), request=OTHER_ID).encode()))
    rows = events()
    rows[1]["id"] = PRODUCTS[0]
    unverified(check(rows))
    for index in (0, 1, 3):
        rows = events()
        rows[index]["http.req.id"] = OTHER_ID
        unverified(check(rows))


@pytest.mark.parametrize("order", ["", "0133", "123", "023", "012", "1023", "0213", "0132", "01223", "01230"])
def test_required_order_and_cardinality_even_at_equal_timestamps(order):
    rows = events()
    rows[3]["http.resp.took_ms"] = 0
    for row in rows:
        row["timestamp"] = rows[0]["timestamp"]
    assert check(rows).stage == "list_rpc"
    unverified(check([rows[int(i)] for i in order]))


@pytest.mark.parametrize(
    "index,key,value",
    [
        (0, "severity", "warning"),
        (1, "message", "serving cart page"),
        (2, "severity", "debug"),
        (2, "message", "unexpected warning"),
        (3, "http.resp.status", "200"),
        (3, "http.resp.status", 500),
        (3, "http.resp.bytes", len(BODY.decode())),
        (3, "http.resp.bytes", float(len(BODY))),
        (3, "http.resp.took_ms", -1),
        (3, "http.resp.took_ms", True),
        (3, "http.resp.took_ms", 2.0),
        (3, "http.resp.took_ms", 2**63),
    ],
)
def test_event_markers_and_response_counters_require_exact_values_and_types(index, key, value):
    rows = events()
    rows[index][key] = value
    unverified(check(rows))


@pytest.mark.parametrize(
    "stamp",
    [
        None,
        42,
        "2025-03-01T01:02:03",
        "2025-02-29T01:02:03Z",
        "2025-03-01T01:02:03.9999999999Z",
        "2025-03-01T01:02:03+24:00",
        "2025-03-01T01:02:03.999999997Z",
        "2025-03-01T01:02:04.000000002Z",
    ],
)
def test_missing_invalid_or_out_of_order_warning_time_abstains(stamp):
    rows = events()
    rows[2]["timestamp"] = stamp
    unverified(check(rows))


def test_equivalent_offsets_are_compared_as_instants():
    rows = events()
    rows[1]["timestamp"] = "2025-03-01T09:02:03.999999998+08:00"
    rows[2]["timestamp"] = "2025-02-28T20:02:03.999999999-05:00"
    assert check(rows).stage == "list_rpc"


@pytest.mark.parametrize(
    "end,duration,stage",
    [
        ("2025-03-01T01:02:05Z", 2, "list_rpc"),
        ("2025-03-01T01:02:05.000000001Z", 2, "unverified"),
        ("2025-03-01T01:02:04Z", 1002, "list_rpc"),
        ("2025-03-01T01:02:04Z", 1003, "unverified"),
        ("2055-01-01T00:00:00Z", 2, "unverified"),
    ],
)
def test_duration_agrees_with_start_and_finish_within_one_second(end, duration, stage):
    rows = events()
    rows[-1].update({"timestamp": end, "http.resp.took_ms": duration})
    assert check(rows).stage == stage


@pytest.mark.parametrize(
    "extra",
    [
        '"http.req.id": "' + REQUEST + '"',
        '"http.req.id": "' + OTHER_ID + '"',
        '"error": "second"',
        '"opaque": {"same": 1, "same": 1}',
    ],
)
def test_duplicate_keys_in_either_order_never_supply_or_hide_a_warning(extra):
    lines = log_bytes(events()).splitlines()
    warning = lines[2][1:-1]
    for fields in ((extra.encode(), warning), (warning, extra.encode())):
        lines[2] = b"{" + b",".join(fields) + b"}"
        unverified(check(logs=b"\n".join(lines)))


@pytest.mark.parametrize("suffix", [b"\n{", b"\n\xff", b"\n[]", b'\n{"n": NaN}'])
def test_broken_input_even_after_completion_invalidates_log_coverage(suffix):
    unverified(check(logs=log_bytes(events()) + suffix))


def test_maximum_capture_length_is_inclusive_and_independent_for_both_inputs():
    body = BODY.ljust(MAX_BYTES)
    logs = log_bytes(events(body)).ljust(4 * MAX_BYTES)
    assert check(body=body, logs=logs).stage == "list_rpc"
    unverified(check(logs=log_bytes(events()).ljust(4 * MAX_BYTES + 1)))
    assert check(body=body + b" ", logs=logs).stage == "unusable"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"http_status": 99},
        {"http_status": 600},
        {"http_status": 200.0},
        {"expected_cards": 5},
        {"expected_cards": False},
        {"session": REQUEST},
        {"product_id": "bad"},
    ],
)
def test_out_of_scope_capture_metadata_is_rejected(kwargs):
    with pytest.raises(ValueError):
        check(**kwargs)


def test_exports_only_categories_counts_citations_and_fixed_advice(capsys, caplog):
    body = page(SESSION, PRODUCTS).encode()
    results = [
        check(),
        check(events(error=DETAIL)),
        check(events(error=None)),
        check(events(error=PRIVATE)),
        check(events(body), body=body),
        check(logs=b""),
        check(http_status=503),
        check(body=page(OTHER_SESSION, ()).encode()),
    ]
    assert [r.stage for r in results] == [
        "list_rpc",
        "detail_rpc",
        "no_warning_observed",
        "unrecognized",
        "conflict",
        "unverified",
        "http_failure",
        "unusable",
    ]
    assert [(r.status, r.visible_cards) for r in results[-2:]] == [("failed", None), ("unknown", None)]
    for result in results:
        assert set(result.as_dict()) == {
            "status",
            "reason",
            "visible_cards",
            "stage",
            "warning_line",
            "rpc_code",
            "advice",
        }
    output = capsys.readouterr()
    text = repr(results) + json.dumps([r.as_dict() for r in results], ensure_ascii=False)
    text += output.out + output.err + caplog.text
    for secret in (
        REQUEST,
        SESSION,
        OTHER_SESSION,
        DEFAULT_PRODUCT,
        *PRODUCTS,
        PRIVATE,
        "2025-03-01",
        "/product/",
    ):
        assert secret not in text


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("app", "cartservice"),
        ("namespace", "wrong"),
        ("app", None),
        ("namespace", ""),
        ("pod", "frontend-b"),
        ("pod_name", "frontend-b"),
        ("hostname", "frontend-b"),
        ("hostname", None),
        ("hostname", "frontend-example "),
        ("pod", []),
        ("pod_name", None),
        ("pod", "frontend-a "),
        ("pod_name", ""),
    ],
)
def test_conflicting_origin_on_any_matching_line_invalidates_attribution(key, value):
    for i in range(4):
        rows = events()
        for row in rows:
            row.update(pod="frontend-example", app="frontend", namespace="boutique")
        rows[i][key] = value
        unverified(check(rows))


def test_optional_pod_aliases_and_valid_other_requests():
    rows = events()
    rows[0].update(pod_name="frontend-example", app="frontend", hostname="frontend-example")
    rows[2].update(pod="frontend-example", namespace="boutique")
    rows.insert(1, {**rows[2], "http.req.id": OTHER_ID, "pod": "frontend-b", "error": DETAIL})
    result = check(rows)
    assert (result.stage, result.warning_line) == ("list_rpc", 4)
    rows[-1].update(pod_name="frontend-b")
    unverified(check(rows))


@pytest.mark.parametrize(
    "bad", [REQUEST + " ", REQUEST[:-1], "broken", OTHER_ID.replace("4333", "1333"), {}, 4]
)
def test_ambiguous_same_product_warning_is_not_absence(bad):
    rows = events()
    rows[2]["http.req.id"] = bad
    unverified(check(rows))
    rows[2]["session"] = OTHER_SESSION
    assert check(rows).stage == "no_warning_observed"


@pytest.mark.parametrize(
    ("details", "stage"),
    [
        ("<b>Pod: </b>frontend-example", "list_rpc"),
        ("<b>Cluster: </b>foo<br/><b>Zone: </b>z1<br/><b>Pod: </b>frontend-example", "list_rpc"),
        ("Deployment details are still loading. Try refreshing this page.", "list_rpc"),
        ("<b>Cluster: </b>frontend-b<br/>", "list_rpc"),
        ("<b>Pod: </b>frontend-b", "unverified"),
        ("<b>Pod: </b>frontend-example <b>Pod: </b>frontend-example", "unverified"),
        ("<b>Pod: </b>", "unverified"),
        ("frontend-example<b>Pod: </b>", "unverified"),
        ("<b>Pod: </b>frontend-example extra", "unverified"),
    ],
)
def test_page_hostname_is_an_optional_veto_not_a_card_requirement(details, stage):
    body = BODY.replace(b"<b>Pod: </b>frontend-example", details.encode())
    rows = events(body)
    assert check(rows, body=body).stage == "list_rpc"
    for row in rows:
        row["pod"] = "frontend-example"
    r = check(rows, body=body)
    assert (r.stage, r.status, r.visible_cards) == (stage, "violation", 0)
    assert "frontend-example" not in json.dumps(r.as_dict())
    if stage == "unverified":
        unverified(r)

@pytest.mark.parametrize("name,expected", [("frontend-example", "list_rpc"), ("frontend-b", "unverified")])
def test_hostname_alone_must_agree_with_the_default_deployment_footer(name, expected):
    rows = events()
    rows[2]["hostname"] = name
    result = check(rows)
    assert (result.stage, result.visible_cards, result.status) == (expected, 0, "violation")
    assert name not in json.dumps(result.as_dict())
