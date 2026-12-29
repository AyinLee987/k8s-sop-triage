"""Synthetic CRI log slices, no kubectl, external credentials or real requests."""

import json

import pytest

from scripts import history_live_front as replay
from triage import remediate, traffic_scope

START = "2024-05-01T01:02:10Z"
END = "2024-05-01T01:02:30Z"
AD = "failed to get ads: rpc error: code = "
AD_LATE = AD + "DeadlineExceeded desc = context deadline exceeded"
AD_REFUSED = AD + "Unavailable desc = transport: dial tcp: connect: connection refused"
FAIL = "rpc error: code = Unavailable desc = connection refused"


def event(
    second, key, msg="request complete", *, error=None, status=200, ms=10, **values
):
    stamp = f"2024-05-01T01:02:{second}Z"
    row = {
        "http.req.id": key,
        "session": "an-opaque-user",
        "http.req.path": "/product/private",
        "http.req.method": "GET",
        "message": msg,
        "timestamp": stamp,
    }
    if error:
        row["error"] = error
    if msg == "request complete":
        row.update({"http.resp.status": status, "http.resp.took_ms": ms})
    return stamp + " " + json.dumps({**row, **values})


def ad(second, key, detail=AD_REFUSED, **kw):
    return event(second, key, "failed to retrieve ads", error=detail, **kw)


def observe(lines):
    captured = "\n".join(line.partition(" ")[2] for line in lines)
    obs = remediate.observe(replay._Poll(captured), START, min_seconds=0, max_seconds=0)
    obs.update(seconds=15, seconds_basis=traffic_scope.SINCE)
    assert remediate.reliable_observation(obs)
    return obs


def summary(lines, captured=None):
    return replay.summarize(
        "\n".join(lines), START, END, observe(lines if captured is None else captured)
    )


def test_rebuild_ordered_slice_and_keep_later_traffic():
    history = [ad("08.020", "h", AD_LATE), event("08.021", "h", ms=181)]
    poll = [ad(10, "current"), event("10.003", "current"), event(20, "slow", ms=180)]
    later = [ad(29, "after", AD_LATE), event("29.001", "after", ms=140)]
    out = summary(history + poll + later, poll)
    assert out["alignment"]["status"] == "matched_prefix"
    assert out["alignment"]["cuts"] == 2
    assert out["sample"]["requests"] == 2 and out["sample"]["slow_180ms"] == 1
    assert out["sample"]["signals"]["ad_refused"] == {
        "linked": 1,
        "slow_180ms": 0,
        "under_100ms": 1,
        "http_200": 1,
        "http_5xx": 0,
        "from_left": 0,
    }
    assert out["before"]["signals"]["ad_timeout"]["slow_180ms"] == 1
    assert out["sample"]["signals"]["ad_timeout"]["linked"] == 0
    assert out["tail"]["signals"]["ad_timeout"]["linked"] == 1
    public = json.dumps(out)
    for private in (
        "2024-",
        "private",
        "opaque-user",
        "context deadline",
        "current",
        "after",
        "01:02",
    ):
        assert private not in public


@pytest.mark.parametrize(
    "prefix",
    [
        "could not retrieve products: ",
        "could not retrieve product: ",
        "could not retrieve product #SKU01: ",
    ],
)
def test_500_catalog_and_partial_recommendation_are_separate(prefix):
    poll = [
        event(11, "u", "request error", error=prefix + FAIL),
        event("11.005", "u", status=500, ms=500),
        event(
            12,
            "v",
            "failed to get product recommendations",
            error="failed to get recommended product info (#SKU1): " + FAIL,
        ),
        event("12.2", "v", ms=210),
        event(13, "w", "failed to get product recommendations", error=FAIL),
        event(13, "w"),
    ]
    signals = summary(poll)["sample"]["signals"]
    assert (
        signals["catalog_error"]["http_5xx"]
        == signals["catalog_error"]["slow_180ms"]
        == 1
    )
    assert (
        signals["catalog_detail_warning"]["linked"]
        == signals["catalog_detail_warning"]["http_200"]
        == 1
    )


def test_exclusions_preserve_original_observation_counts():
    records = []
    for i, s in enumerate(
        [
            *remediate.AMBIENT_SESSIONS,
            remediate.PROBE_SESSION_PREFIX + "test",
            "x-readiness-probe",
        ]
    ):
        records.extend([ad(11, str(i), session=s), event(11, str(i), session=s)])
    records.extend([event(12, "id", **{"http.req.path": "/_healthz"}), event(13, "ok")])
    out = summary(records)
    assert out["sample"]["requests"] == 1
    assert out["sample"]["signals"]["ad_refused"]["linked"] == 0
    assert not out["unmatched"]["sample_max"]


def test_compatibility_requires_health_count_too():
    sample = [event(11, "a"), event(12, "b", session="x-liveness-probe")]
    missing = summary(sample[:1], sample)
    assert missing["alignment"]["status"] == "counter_mismatch"
    assert missing["sample"] is None and missing["post_start"]["requests"] == 1


def test_warning_before_since_goes_with_current_completion():
    lines = [ad("09.999999999", "a"), event("10.000000001", "a")]
    out = summary(lines, lines[1:])
    assert out["before"]["signals"]["ad_refused"]["linked"] == 0
    assert out["sample"]["signals"]["ad_refused"]["from_left"] == 1


@pytest.mark.parametrize(
    "context",
    [
        {"session": "other"},
        {"session": ""},
        {"app": "wrong"},
        {"namespace": "other"},
        {"container": "other"},
        {"timestamp": "bad"},
        {"severity": "error"},
        {"http.req.method": "POST"},
        {"http.req.id": "wrong"},
        {"http.req.path": "/"},
    ],
)
def test_uncertain_context_stays_unmatched(context):
    out = summary([ad(11, "same", **context), event(11, "same")])
    assert out["sample"]["signals"]["ad_refused"]["linked"] == 0
    assert out["unmatched"]["sample_min"] == {"ad_refused": 1}


def test_stale_and_unknown_warnings_do_not_count_as_fast_failed_calls():
    out = summary(
        [
            ad(11, "z", AD_LATE),
            event(12, "z"),
            ad(13, "b", AD + "Unavailable desc = transport closed"),
            event(13, "b", ms=182),
            ad(14, "c", "unknown"),
            event(14, "c"),
        ]
    )
    counts = out["sample"]["signals"]
    assert counts["ad_unavailable_other"]["slow_180ms"] == 1
    assert counts["ad_other"]["linked"] == 1
    assert counts["ad_refused"]["linked"] == 0
    assert out["unmatched"]["sample_min"] == {"ad_timeout": 1}


def test_unlinked_warning_at_unfixed_right_edge_has_bounds():
    poll = [event(11, "a")]
    out = summary(poll + [ad(12, "b")], poll)
    assert out["alignment"]["cuts"] == 2
    assert out["unmatched"]["sample_min"] == out["unmatched"]["tail_min"] == {}
    assert (
        out["unmatched"]["sample_max"]
        == out["unmatched"]["tail_max"]
        == {"ad_refused": 1}
    )


@pytest.mark.parametrize("damage", ["duplicate", "conflict", "invalid_json"])
def test_veto_ambiguous_id(damage):
    row = event(11, "x")
    records = [ad(11, "x"), row]
    if damage == "invalid_json":
        records.insert(
            0,
            ad(11, "x").replace('{"http.req.id"', '{"http.req.id":"x", "http.req.id"'),
        )
    elif damage == "duplicate":
        records.append(row)
    else:
        records.append(event(12, "x"))
    out = summary(records, [row])
    assert out["sample"]["signals"]["ad_refused"]["linked"] == 0
    assert out["unmatched"]["sample_min"] == {"ad_refused": 1}


def test_no_prefix_does_not_fill_zeroes():
    poll = [event(11, "u"), event(13, "v", status=500)]
    for captured, reason in (
        ([], "insufficient_completions"),
        (poll[:1], "insufficient_completions"),
        ([event(11, "u"), event(13, "v")], "counter_mismatch"),
    ):
        out = summary(captured, poll)
        assert out["sample"] is out["tail"] is None
        assert out["alignment"]["status"] == reason
        assert out["alignment"]["compatible_requests"] == [0, 2]


@pytest.mark.parametrize(
    "lines",
    [[event(13, "a"), event(11, "b")], [event("30.000000001", "z")], ["no timestamp"]],
)
def test_clock_contract(lines):
    with pytest.raises(ValueError):
        summary(lines, [event(12, "a")])


def test_bad_ticket():
    req = event(11, "z")
    with pytest.raises(ValueError):
        replay.summarize(req, "2024-05-01T01:02:01Z", END, observe([req]))


def test_completion_repeated_after_cut_is_not_another_visitor():
    completion = event(11, "one")
    out = summary([completion, completion], [completion])
    assert out["sample"]["requests"] == 1
    assert out["tail"]["requests"] == 0
    assert out["tail"]["duplicate"] == 1


def test_separate_catalog_and_ad_warnings_on_same_page():
    out = summary(
        [
            event(
                11,
                "a",
                "failed to get product recommendations",
                error="failed to get recommended product info (#SKU1): " + FAIL,
            ),
            ad(11, "a"),
            event(11, "a"),
        ]
    )
    assert out["sample"]["requests"] == 1
    signals = out["sample"]["signals"]
    assert (
        signals["catalog_detail_warning"]["linked"]
        == signals["ad_refused"]["linked"]
        == 1
    )
    assert out["unmatched"]["sample_max"] == {}


def test_competing_ad_codes_count_as_unmatched():
    out = summary([ad(11, "a"), ad(11, "a", AD_LATE), event(11, "a")])
    assert out["unmatched"]["sample_min"] == {"ad_timeout": 1, "ad_refused": 1}
    assert all(x["linked"] == 0 for x in out["sample"]["signals"].values())


def test_conflicting_status_cannot_join():
    out = summary([ad(11, "a", **{"http.resp.status": 500}), event(11, "a")])
    assert out["unmatched"]["sample_min"] == {"ad_refused": 1}


def test_direct_catalog_error_does_not_explain_unrelated_500():
    out = summary(
        [
            event(
                11, "a", "request error", error="could not retrieve product: " + FAIL
            ),
            event(11, "b", status=500, ms=180),
        ]
    )
    assert out["sample"]["signals"]["catalog_error"]["linked"] == 0
    assert out["unmatched"]["sample_min"] == {"catalog_error": 1}


def test_same_count_different_quantiles_is_mismatch():
    out = summary([event(11, "x", ms=47)], [event(11, "x", ms=48)])
    assert out["alignment"]["status"] == "counter_mismatch"


def test_restore_log_order_without_sorting():
    a = event(15, "a", ms=321)
    b = event(13, "b", ms=5)
    raw = "\n".join([event("09", "p"), event("08", "q"), a, b])
    out = replay.summarize(raw, START, END, observe([a]), allow_inversions=True)
    assert out["alignment"]["inversions"] == 2
    assert out["alignment"]["max_drop_ns"] == 2 * 10**9
    assert out["alignment"]["pre_lines"] == 2
    assert out["sample"]["slow_180ms"] == 1 and out["tail"]["slow_180ms"] == 0
    with pytest.raises(ValueError, match="noncontiguous"):
        replay.summarize(
            a + "\n" + event("09", "p"), START, END, observe([a]), allow_inversions=True
        )


def test_whole_second_window_is_a_separate_readout():
    before, ok, extra, at_end = (
        event("09", "a"),
        event(11, "b"),
        event(24, "c", ms=199),
        event(25, "d"),
    )
    obs = observe([ok])
    counted = replay.nominal_window(f"{before}\n{ok}\n{at_end}\n{extra}", obs)
    assert counted["requests"] == 2 and counted["slow_180ms"] == 1
    assert obs["requests"] == 1
    with pytest.raises(ValueError):
        replay.nominal_window("malformed", obs)


@pytest.mark.parametrize(
    "ms,conflict,expected", [(30, False, 1), (180, False, 1), (180, True, 0)]
)
def test_refusal_is_not_automatically_a_slow_order(ms, conflict, expected):
    from scripts import handoff_live as live

    order = {"http.req.method": "POST", "http.req.path": "/cart/checkout"}
    reason = "rpc error: code = Code(400) desc = Sorry, we cannot process visa_electron credit cards. Only VISA or MasterCard is accepted."
    poll = [event("20.001", "one", "request error", error=reason, **order)]
    if conflict:
        poll.append(
            event("20.002", "one", "request error", error="other error", **order)
        )
    poll.append(event("20.015", "one", status=500, ms=ms, **order))
    data = live.refusal("\n".join(poll), observe(poll), summary(poll))
    assert data["observed"] == expected
    assert data["slow_180ms"] == int(ms >= 180 and expected)


def test_unmatched_capture_does_not_imply_no_refusals():
    from scripts import handoff_live as live

    assert (
        live.refusal(
            "", {"card_rejected": 1, "legacy_card_rejected": 0}, {"sample": None}
        )["observed"]
        is None
    )
