"""Versioned user-side traffic and read-only checks of partial, synthetic log pages."""

import json

import pytest
from test_failure_timing import ok
from test_frontend_failures import SECRET, text, trace
from test_sample_match import data, observe

from scripts import health_scope_audit as audit
from triage import remediate, sample_match, traffic_scope
from triage.request_sample import completion
from triage.trajectory import observation_events

HEALTH = "x-readiness-probe"


def read(i, path="/", session="user", ms=12):
    return ok(i, ms=ms, session=session, **{"http.req.method": "GET", "http.req.path": path})


def test_current_and_legacy_matching_are_disjoint_and_do_not_rewrite_historical_prompts(tmp_path):
    page = [read(1), read(2, "/_healthz"), read(3, session=HEALTH), read(4, "/_healthz/")]
    stats, sample = observe(page)
    assert stats["requests"] == stats["excluded_health_lines"] == 2
    record = data(stats, page)
    view = sample_match.inspect(record, sample)
    assert view["matched"] == 2 and view["absent"] == view["unknown"] == view["changed"] == 0
    sample_match.publish(tmp_path, record, sample)
    assert sample_match.restore(tmp_path, record) == {**view, "saved": True}
    # Compare two same-wording, pre-clock records. New clocks require a versioned aggregate.
    prior = {k: v for k, v in stats.items() if k != "seconds_basis"}
    prior["summary_revision"] = traffic_scope.PAGE_SUMMARY
    old = {k: v for k, v in prior.items() if k not in ("traffic_scope", "excluded_health_lines", "observation_revision")}
    historical = data(old, page)
    assert data(prior, page)["messages"] == historical["messages"]
    # The identical same-text log page now has two more candidates for the old population.
    for schema, expected in ((record, 2), (data(prior, page), 2), (historical, 4)):
        seen, _ = sample_match._collect(schema, observation_events(schema))
        assert sum(item is not None for _, item, _ in seen.values()) == expected
    assert sample_match.restore(tmp_path, historical)["reason"] == "missing"
    assert sample_match.inspect(historical, sample) is None


def test_an_unversioned_saved_sample_still_validates_under_its_original_scope(tmp_path):
    page = [read(1), read(2, "/_healthz", HEALTH)]
    # The prior measurement included the fast health check and retained its identity.
    stats, _ = observe([read(1), read(2)])
    del stats["traffic_scope"], stats["excluded_health_lines"]
    assert not remediate.consistent_observation(stats)
    del stats["observation_revision"]
    assert not remediate.consistent_observation(stats)
    del stats["seconds_basis"]
    stats["summary_revision"] = traffic_scope.PAGE_SUMMARY
    rows = [remediate._completed(r, r["http.req.id"], r["session"]) for r in page]
    sample = sample_match.Sample(stats, rows, text(page))
    record = data(stats, page)
    sample_match.publish(tmp_path, record, sample)
    result = sample_match.restore(tmp_path, record)
    assert result["matched"] == 2 and result["requests"] == 2


@pytest.mark.parametrize("scope", [False, "future", "", None, 1, []])
def test_explicit_unknown_versions_do_not_create_evidence(scope):
    page = [read(1), read(2, "/_healthz")]
    stats, _ = observe(page)
    stats["traffic_scope"] = scope
    record = data(stats, page)
    seen, _ = sample_match._collect(record, observation_events(record))
    assert not any(item for _, item, _ in seen.values())
    assert traffic_scope.recorded_scope({"observed": stats}) == "unknown"


def test_each_page_is_counted_once_and_overlapping_ids_only_once_in_union():
    rows = [read(1, ms=180), *[read(i) for i in range(2, 20)], read(20, "/_healthz", HEALTH)]
    records = [
        ("FL02-r1", trace(rows, rows)),
        ("FL02-r2", trace([rows[0], rows[-1], rows[-1]])),
    ]
    result = audit.audit(records)
    assert result["pages"] == 3 and result["affected_traces"] == 2
    assert result["distinct"] == {
        "visible_completions": 20,
        "health": 1,
        "readiness": 1,
        "liveness": 0,
        "health_non_200": 0,
        "slow_health": 0,
        "remaining": 19,
        "slow_remaining": 1,
        "changed_checks": ["over_5_percent_slow"],
    }
    assert [r["call"] for r in result["runs"][0]["changed_pages"]] == [1, 2]
    assert all(v not in json.dumps(result) for v in (HEALTH, "/_healthz", "frontend-abc", SECRET))
    assert completion(rows[-1]) is None and completion(rows[-1], scope=None)


def test_same_request_with_different_population_is_removed_even_if_repeated():
    record = trace([read(1), read(2, "/_healthz", HEALTH)], [read(2)], [read(2, "/_healthz", HEALTH)])
    result = audit.audit([("FL02-r1", record)])
    assert result["distinct"]["visible_completions"] == 1 and not result["distinct"]["health"]


def test_audit_does_not_read_other_traces_or_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "FL02-r1.json"
    path.write_text(json.dumps(trace([read(1)])), encoding="utf-8")
    monkeypatch.setattr(audit.trajectory_cost, "DEFAULT", path)
    dest = tmp_path / "report.json"
    assert audit.main(["--out", str(dest)]) == 0
    first = dest.read_bytes()
    assert json.loads(first)["traces"] == 1
    with pytest.raises(SystemExit):
        audit.main(["--out", str(dest)])
    assert dest.read_bytes() == first
    for name, payload in [
        ("unknown", trace([read(1)])),
        ("FL02-r1", data(observe([read(1)])[0], [read(1)])),
    ]:
        with pytest.raises(ValueError):
            audit.audit([(name, payload)])
