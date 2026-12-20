"""Independent synthetic user traffic and product probes. No network, cluster or archived inputs."""

import json
from calendar import timegm
from dataclasses import replace

import pytest
from test_observation_regression import complete
from test_product_page import DEFAULT_PRODUCT, PRODUCTS, REQUEST, SESSION, page
from test_product_review import (
    DETAIL,
    LIST,
    OTHER_ID,
    OTHER_SESSION,
    PRIVATE,
    events,
    log_bytes,
)

from triage.product_recovery import Window, compare

SECOND = 10**9
START = timegm((2025, 3, 1, 1, 2, 0)) * SECOND
HTTP = {
    "before_requests": 30,
    "after_requests": 30,
    "before_recovered": False,
    "after_recovered": True,
    "improved": True,
}
DUPLICATE = (*PRODUCTS[:3], PRODUCTS[0])


def window(after, kind="list", *, homes=27, user_status=None, session=None, request=None):
    """Emit one minute of user completions and one distinct, independently matched probe."""
    minute = "03" if after else "02"
    start = START + int(after) * 60 * SECOND
    session = session or (OTHER_SESSION if after else SESSION)
    request = request or (OTHER_ID if after else REQUEST)
    cards, error = {
        "ok": (PRODUCTS, None),
        "list": ((), LIST),
        "detail": ((), DETAIL),
        "duplicate": (DUPLICATE, None),
        "conflict": (PRODUCTS, LIST),
    }[kind]
    body = page(session, cards, request=request).encode()
    probe = events(body, error)
    for row in probe:
        row.update(
            {
                "timestamp": row["timestamp"].replace("01:02:", f"01:{minute}:"),
                "http.req.id": request,
                "session": session,
            }
        )
    if user_status is None:
        user_status = 200 if after else 503
    routes = (
        [("/", 200)] * homes + [("/cart/checkout", 200)] * 2 + [("/product/" + DEFAULT_PRODUCT, user_status)]
    )
    users = []
    for i, (path, status) in enumerate(routes):
        user = complete(f"synthetic-user-{minute}-{i}", status, path=path)
        user.update(session=f"synthetic-shopper-{minute}", timestamp=f"2025-03-01T01:{minute}:01.{i:03}Z")
        users.append(user)
    return Window(
        start_ns=start, stop_ns=start + 60 * SECOND, logs=log_bytes(users + probe), body=body, session=session
    )


def _rows(sample):
    return [json.loads(line) for line in sample.logs.splitlines()]


def _compare(before, after):
    result = compare(before, after)
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for secret in (
        PRIVATE,
        REQUEST,
        OTHER_ID,
        SESSION,
        OTHER_SESSION,
        DEFAULT_PRODUCT,
        *PRODUCTS,
        "synthetic-user",
        "synthetic-shopper",
        "2025-03-01",
        "http.req.",
        "/product/",
        "Sample item",
    ):
        assert secret not in text
    return result


def _unknown(before, after):
    result = _compare(before, after)
    assert (result["state"], result["transition"]) == ("unverified", "unknown")
    return result


@pytest.mark.parametrize(
    "prior,current,transition",
    [
        ("list", "ok", "restored"),
        ("list", "detail", "persistent"),
        ("ok", "list", "regressed"),
        ("ok", "ok", "stable"),
    ],
)
def test_identical_user_recovery_does_not_choose_the_product_transition(prior, current, transition):
    before, after = window(False, prior), window(True, current)
    assert before.stop_ns == after.start_ns
    result = _compare(before, after)
    assert result["state"] == "checked" and result["transition"] == transition
    assert result["http"] == HTTP
    assert result["after_disagreement"] is (current != "ok")
    for side, kind in (("before", prior), ("after", current)):
        item = result[side]
        assert item["status"] == ("ok" if kind == "ok" else "violation")
        assert item["visible_cards"] == (4 if kind == "ok" else 0)
        assert (item["stage"], item["rpc_code"]) == {
            "ok": ("no_warning_observed", None),
            "list": ("list_rpc", "Unavailable"),
            "detail": ("detail_rpc", "NotFound"),
        }[kind]


def test_four_cards_can_hide_a_duplicate_without_any_rpc_warning():
    result = _compare(window(False, "ok"), window(True, "duplicate"))
    assert result["transition"] == "regressed" and result["after_disagreement"] is True
    item = result["after"]
    assert (item["visible_cards"], item["reason"], item["rpc_code"]) == (4, "duplicate_product", None)


@pytest.mark.parametrize("change", [{"homes": 26}, {"user_status": 503}])
def test_a_probe_cannot_fill_a_short_user_sample_or_erase_a_real_failure(change):
    result = _compare(window(False), window(True, **change))
    assert (result["state"], result["transition"]) == ("checked", "persistent")
    assert result["http"] == HTTP | {
        "after_requests": change.get("homes", 27) + 3,
        "after_recovered": False,
        "improved": False,
    }
    assert result["after_disagreement"] is False


def test_no_user_observations_is_not_a_clean_window():
    after = window(True)
    result = _unknown(window(False), replace(after, logs=log_bytes(_rows(after)[30:])))
    assert result["http"] is None


@pytest.mark.parametrize("code", [200, 503])
def test_unreadable_or_failed_probe_preserves_the_independent_http_result(code):
    after = window(True)
    rows = _rows(after)
    body = b"private-unusable-page"
    rows[-1].update({"http.resp.status": code, "http.resp.bytes": len(body)})
    result = _unknown(window(False), replace(after, http_status=code, body=body, logs=log_bytes(rows)))
    assert result["http"] == HTTP and "private-unusable-page" not in json.dumps(result)


@pytest.mark.parametrize(
    "damage", ["no_page", "missing_start", "missing_warning_id", "bytes", "session", "conflict"]
)
def test_a_red_or_green_page_alone_cannot_attest_the_transition(damage):
    after = window(True, "conflict" if damage == "conflict" else "list")
    rows = _rows(after)
    if damage == "no_page":
        rows = rows[:30]
    elif damage == "missing_start":
        del rows[30]
    elif damage == "missing_warning_id":
        del rows[-2]["http.req.id"]
    elif damage == "bytes":
        rows[-1]["http.resp.bytes"] += 1
    elif damage == "session":
        rows[-2]["session"] = "other"
    _unknown(window(False), replace(after, logs=log_bytes(rows)))


@pytest.mark.parametrize("kwargs", [{"session": SESSION}, {"request": REQUEST}])
def test_even_internally_matched_probes_must_be_independent(kwargs):
    _unknown(window(False), window(True, **kwargs))


@pytest.mark.parametrize(
    "change",
    [
        {"scope": "elsewhere"},
        {"product_id": PRODUCTS[0]},
        {"expected_cards": 3},
        {"expected_cards": True},
        {"start_ns": START + 60 * SECOND - 1},
        {"stop_ns": START + 60 * SECOND},
        {"start_ns": False},
    ],
)
def test_both_samples_must_measure_the_same_contract_in_ordered_disjoint_windows(change):
    _unknown(window(False), replace(window(True), **change))


@pytest.mark.parametrize("index", [0, -2])
@pytest.mark.parametrize("stamp", ["2025-03-01T01:02:59.999999999Z", "2025-03-01T01:04:00Z", "not-a-time"])
def test_every_user_and_probe_timestamp_must_be_in_the_half_open_window(index, stamp):
    after = window(True)
    rows = _rows(after)
    rows[index]["timestamp"] = stamp
    _unknown(window(False), replace(after, logs=log_bytes(rows)))


def test_boundary_nanoseconds_are_included_only_in_their_own_window():
    after = window(True)
    rows = _rows(after)
    rows[0]["timestamp"] = "2025-03-01T01:03:00Z"
    rows.append(rows.pop(29))
    rows[-1]["timestamp"] = "2025-03-01T01:03:59.999999999Z"
    result = _compare(window(False), replace(after, logs=log_bytes(rows)))
    assert result["transition"] == "persistent" and result["http"] == HTTP


def test_disjoint_windows_can_have_a_gap_but_cannot_be_reversed():
    before, after = replace(window(False), stop_ns=START + 30 * SECOND), window(True, "ok")
    result = _compare(before, after)
    assert result["http"] == HTTP and result["transition"] == "restored"
    _unknown(after, before)


@pytest.mark.parametrize("reuse", ["user", "probe", "ambiguous_warning"])
def test_independent_requests_and_scoped_warnings_are_required(reuse):
    before, after = window(False), window(True)
    rows = _rows(after)
    if reuse == "user":
        rows[0]["http.req.id"] = _rows(before)[0]["http.req.id"]
    elif reuse == "probe":
        rows[0]["http.req.id"] = OTHER_ID
    else:
        rows[-2]["error"] = "outer wrapper " + LIST
    _unknown(before, replace(after, logs=log_bytes(rows)))


def test_expected_empty_catalog_does_not_mask_rpc_failure():
    before = replace(window(False, "ok"), expected_cards=0)
    after = replace(window(True, "list"), expected_cards=0)
    report = _unknown(before, after)
    assert report["after"]["status"] == "ok" and report["after"]["stage"] == "list_rpc"
    assert report["after_disagreement"] is None
    assert report["http"] == HTTP


@pytest.mark.parametrize("fault", ["namespace", "app", "container", "message", "http.req.id", "session"])
def test_unbound_user_completion_cannot_be_silently_dropped(fault):
    after = window(True, "ok")
    rows = _rows(after)
    rows[0][fault] = ""
    _unknown(window(False), replace(after, logs=log_bytes(rows)))


@pytest.mark.parametrize("separator", [b"\r", "\u2028".encode(), "\u0085".encode(), b"\x1c"])
def test_both_readers_must_see_the_same_event_boundaries(separator):
    after = window(True)
    _unknown(window(False), replace(after, logs=after.logs.replace(b"\n", separator, 1)))
    result = _compare(window(False), replace(after, logs=after.logs.replace(b"\n", b"\r\n")))
    assert result["transition"] == "persistent"


def test_replayed_user_lines_do_not_create_an_extra_request():
    after = window(True, "ok", homes=26)
    rows = _rows(after)
    result = _compare(window(False), replace(after, logs=log_bytes(rows + [rows[0]])))
    assert result["http"]["after_requests"] == 29 and not result["http"]["after_recovered"]
    assert result["transition"] == "restored"
    _unknown(window(False), replace(after, logs=log_bytes(rows + [{**rows[0], "http.resp.status": 503}])))


def test_after_disagreement_only_depends_on_verified_current_page():
    before = replace(window(False), body=b"")
    after = window(True)
    result = _unknown(before, after)
    assert result["after_disagreement"] is True and result["http"] == HTTP
    assert "synthetic-user" not in repr(after) and OTHER_SESSION not in repr(after)


def test_same_probe_cannot_be_sewn_together_from_two_frontend_pods():
    after = window(True, "list")
    rows = _rows(after)
    rows[-3]["pod"] = "frontend-a"
    rows[-2]["pod_name"] = "frontend-b"
    _unknown(window(False), replace(after, logs=log_bytes(rows)))
