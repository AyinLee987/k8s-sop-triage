import json
from dataclasses import replace

import pytest
from test_log_request_replay import investigation
from test_visible_failures import CODE, MS, pair

from scripts import log_bundle_replay as replay
from triage import log_bundle, log_excerpt, retained_requests


def test_report_separates_pool_restriction_from_total_budget():
    raw = investigation([*pair("a"), *pair("b"), "ok"])
    _, bodies, requests = retained_requests.inspect(raw)
    ceilings, scores = replay.compare(bodies, requests, 1)
    assert ceilings == {"pool": 0, "bridge": 1, "all": 1}
    for method in log_excerpt.MODES:
        assert scores[method]["paired"] == 0
    for scope in log_bundle.SCOPES:
        for schedule in log_bundle.SCHEDULES:
            stats = scores[f"{scope}_{schedule}"]
            assert stats["paired"] == int(scope != "pool") == stats["paired_wins"]


def test_failure_and_timing_slots_share_the_screen_with_new_shapes():
    slow = pair("b", **{CODE: 200, MS: 190})[1]
    raw = investigation([*pair("a"), slow, "payment went through", "tail", "tail2"])
    _, bodies, requests = retained_requests.inspect(raw)
    ceilings, scores = replay.compare(bodies, requests, 2)
    for method in ("pool_balanced", "bridge_balanced", "all_balanced"):
        assert scores[method]["paired"] == scores[method]["slow"] == scores[method]["types"] == 1
        assert scores[method]["lines"] == 4 and scores[method]["bytes"] <= 4096
    assert all(v == 1 for v in ceilings.values())


def test_verify_rows_independently_of_selection_policy(monkeypatch):
    _, bodies, requests = retained_requests.inspect(investigation([*pair(), "ok"]))
    original = log_bundle.choose

    def broken(*args, **kwargs):
        result = original(*args, **kwargs)
        return replace(result, bytes=result.bytes + 1) if kwargs["scope"] == "all" else result

    monkeypatch.setattr(log_bundle, "choose", broken)
    monkeypatch.setattr(replay.study, "_signals", lambda *a: pytest.fail("scored unverified rows"))
    with pytest.raises(ValueError):
        replay.compare(bodies, requests, 1)


def test_valid_citations_do_not_authorize_orphans_or_missing_anchors():
    _, bodies, requests = retained_requests.inspect(investigation([*pair(), "end"]))
    first = {(0, 2)}
    screen = log_excerpt.select(bodies, 1, byte_cap=4096, mode="single")
    with pytest.raises(ValueError):
        replay._check(bodies, requests, 1, 4096, first, set(), screen, "bridge")
    half = log_excerpt.select(bodies, 1, byte_cap=screen.bytes - 1, mode="single")
    assert len(half.indexes) == 1
    with pytest.raises(ValueError):
        replay._check(bodies, requests, 1, 4096, first, set(half.indexes), half, "all")


def test_same_request_repeated_on_different_pages_counted_once():
    err, done = pair()
    _, bodies, requests = retained_requests.inspect(investigation([err, done], [err, done], ["noise"]))
    ceilings, scores = replay.compare(bodies, requests, 1)
    assert all(v == 1 for v in ceilings.values())
    assert all(v["paired"] <= 1 for v in scores.values())
    assert scores["all_requests"]["lines"] == 1 and scores["all_requests"]["failed"] == 0


@pytest.mark.parametrize("cap", [0, 1, 4096])
def test_no_sources_and_no_leak(cap):
    ceilings, scores = replay.compare([], (), 10, cap=cap)
    assert not any(ceilings.values()) and all(not any(row.values()) for row in scores.values())


def test_no_sensitive_content_is_written_and_existing_output_is_untouched(tmp_path, monkeypatch, capsys):
    raw = investigation([*pair(), *(["private"] * 11)])
    data = replay._totals([raw])
    assert data["original"]["runs"] == 1 and set(data["cohort"]) == {"5", "10", "20"}
    monkeypatch.setattr(replay, "audit", lambda: data)
    dest = tmp_path / "audit.json"
    replay.main(["--out", str(dest)])
    text = dest.read_text() + capsys.readouterr().out
    assert not any(k in text for k in ("synthetic-id", "private", "frontend-test-", "request complete"))
    with pytest.raises(SystemExit):
        replay.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes()) == data


def test_an_equal_count_can_still_drop_a_whole_marker():
    screen = log_excerpt.select(["first\nlast"], 1, mode="single", byte_cap=4096)
    counts = replay._difference(screen, {"types": {"one"}}, {"types": {"two"}})
    assert counts["types_wins"] == counts["types_losses"] == 0
    assert counts["types_dropped"] == counts["types_added"] == 1
