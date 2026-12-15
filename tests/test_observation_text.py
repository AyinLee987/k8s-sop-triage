"""The same measurements must mean the same thing to the user, the agent and the reviewer."""

import json

import pytest
from test_sample_match import data, observe

from triage import (
    population_ranks,
    remediate,
    sample_match,
    symptom_scope,
    traffic_scope,
)


def row(i, path, status, elapsed):
    return {
        "message": "request complete",
        "http.req.path": path,
        "http.req.method": "POST" if path == "/cart/checkout" else "GET",
        "http.req.id": f"r{i}",
        "session": "visitor",
        "http.resp.status": status,
        "http.resp.took_ms": elapsed,
        "timestamp": f"2026-01-01T00:00:0{i}Z",
    }


def fixture(*, no_id=False):
    checkout = "/cart/checkout"
    rows = [
        row(1, "/", 200, 10),
        row(2, "/", 503, 180),
        row(3, checkout, 200, 15),
        row(4, checkout, 422, 16),
        row(5, checkout, 500, 99),
        row(6, checkout, 200, 14),
    ]
    rows.append({**rows[4], "message": "request error", "error": "cannot process visa_electron credit cards"})
    if no_id:
        for item in rows:
            del item["http.req.id"]
    stats, _ = observe(rows)
    stats["seconds"] = 75
    return stats


def record(message):
    return {"messages": [{"role": "user", "content": symptom_scope.MARKER + message}]}


@pytest.mark.parametrize("no_id", [False, True])
@pytest.mark.parametrize("median", [False, True])
def test_new_observation_is_explicit_on_inclusive_threshold_status_and_declines(no_id, median):
    stats = fixture(no_id=no_id)
    assert stats["summary_revision"] == traffic_scope.SUMMARY_REVISION
    message = remediate.describe(stats, checkout=median)
    assert "1 个耗时 ≥180 毫秒" in message
    assert "前端返回 HTTP 5xx 共 2 次" in message
    assert "下单 4 次，失败 2 次（非 2xx）" in message
    assert "其中 1 次前端 HTTP 500 对应卡种拒收" in message
    assert ("按条数估算" in message) is no_id
    assert ("按请求编号核对" in message) is not no_id
    assert ("下单请求耗时中位数 15.5 毫秒" in message) is median
    assert not any(word in message for word in ("返回 400", "只接受 VISA", "超过 180", "正常时没有"))
    public = record(message)
    assert "before" not in public
    ranks = population_ranks.read(public)
    assert ranks["legacy_possible"] is False
    assert ranks["checkout_p50_ms"] == (15.5 if median else None)
    measured = symptom_scope.monitor(public)
    for key, number in {
        "requests": 6,
        "slow": 1,
        "orders": 4,
        "failed": 2,
        "http_5xx": 2,
        "card_refusals": 1,
    }.items():
        assert measured[key] == number
    assert sample_match._measurement({**public, "before": stats}) == stats


def test_legacy_text_is_unchanged_and_only_original_version_binds():
    stats = fixture()
    current = remediate.describe(stats, checkout=True)
    old = dict(stats)
    old.pop("summary_revision")
    old.pop("seconds_basis")
    assert not sample_match._measurement({**record(remediate.describe(old, checkout=True)), "before": old})
    old.pop("observation_revision")
    historical = remediate.describe(old, checkout=True)
    assert "1 个超过 180 毫秒" in historical and "返回 500 的请求 2 个" in historical
    assert "返回 400" in historical
    assert symptom_scope.monitor(record(current)) == symptom_scope.monitor(record(historical))
    assert sample_match._measurement({**record(historical), "before": old}) == old
    assert not sample_match._measurement({**record(historical), "before": stats})
    assert not sample_match._measurement({**record(current), "before": old})
    changed = {**stats, "summary_revision": "unknown"}
    assert not sample_match._measurement({**record(current), "observed": changed})
    with pytest.raises(ValueError):
        remediate.describe(changed)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("≥180", ">180"),
        ("5xx", "500"),
        ("非 2xx", "HTTP 500"),
        ("（按请求编号核对）", "（缺少请求编号，按请求编号核对）"),
        ("约占 16.7%", "约占 50.0%"),
        ("下单 4 次", "下单 1 次"),
        ("1 次前端 HTTP 500", "3 次前端 HTTP 500"),
    ],
)
def test_mixed_or_contradictory_summary_does_not_supply_evidence(field, bad):
    message = remediate.describe(fixture(), checkout=True)
    assert field in message
    altered = record(message.replace(field, bad))
    assert not symptom_scope.monitor(altered)
    assert not population_ranks.read(altered)


def test_probe_only_measurement_does_not_claim_frontend_is_idle():
    stats, _ = observe([row(1, "/_healthz", 200, 1)])
    assert "没有可计入用户侧的前端请求" in remediate.describe(stats)
    assert "没有处理任何请求" not in remediate.describe(stats)


def test_new_summary_with_matching_tool_evidence_can_be_restored(tmp_path):
    page = [row(1, "/", 503, 180), row(2, "/cart/checkout", 200, 2)]
    stats, sample = observe(page)
    raw = data(stats, page)
    path = sample_match.publish(tmp_path, raw, sample)
    summary = json.loads((path / "sample.json").read_bytes())
    assert summary["matched"] == 2
    assert sample_match.restore(tmp_path, raw)["matched"] == 2
