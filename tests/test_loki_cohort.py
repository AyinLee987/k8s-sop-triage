"""All user-traffic series, including both error buckets and the rejection subtraction, share a cohort."""

import re
from pathlib import Path

import yaml

from triage.remediate import AMBIENT_SESSIONS, PROBE_SESSION_PREFIX
from triage.traffic_scope import HEALTH_PATH, HEALTH_SESSIONS


def load_group():
    config = Path(__file__).resolve().parents[1] / "monitoring/loki-rules-boutique.yaml"
    manifest = yaml.safe_load(config.read_text(encoding="utf8"))
    assert manifest["metadata"] == {
        "name": "loki-rules-boutique",
        "namespace": "monitoring",
        "labels": {"loki_rule": ""},
    }
    groups = yaml.safe_load(manifest["data"]["boutique-user-side.yaml"])["groups"]
    assert len(groups) == 1
    return groups[0]


def test_existing_alert_names_holds_thresholds_and_routing():
    group = load_group()
    assert group["name"] == "boutique-user-side"
    assert group["interval"] == "30s"
    expected = {
        "BoutiqueSlowRequests": ("1m", "> 0.05", "[2m]", 2),
        "BoutiqueServerErrors": ("1m", "> 2", "[5m]", 3),
        "BoutiqueCheckoutSlow": ("2m", "> 200", "[5m]", 1),
    }
    assert len(group["rules"]) == len(expected)
    assert {rule["alert"] for rule in group["rules"]} == set(expected)
    for rule in group["rules"]:
        hold, threshold, window, count = expected[rule["alert"]]
        assert rule["for"] == hold
        assert rule["labels"] == {"severity": "warning", "namespace": "boutique", "service": "frontend"}
        assert rule["expr"].strip().endswith(threshold)
        assert rule["expr"].count(window) == count
        if rule["alert"] == "BoutiqueSlowRequests":
            assert rule["expr"].count("http_resp_took_ms >= 180") == 1
        if rule["alert"] == "BoutiqueCheckoutSlow":
            assert "quantile_over_time(0.5," in rule["expr"]


def test_every_user_series_excludes_probe_and_crawler():
    expressions = [rule["expr"] for rule in load_group()["rules"]]
    selector = '{namespace="boutique", app="frontend", container="server"}'
    streams = re.findall(re.escape(selector) + r".*?\[[25]m\]", "\n".join(expressions), re.DOTALL)
    assert sum(expr.count(selector) for expr in expressions) == len(streams) == 6
    for stream in streams:
        [regex] = re.findall(r'\| session !~ "([^"]+)"', stream)
        assert stream.index("| json") < stream.index("| session") < stream.index('| __error__=""')
        assert stream.count(f'| http_req_path!="{HEALTH_PATH}"') == 1
        for session in [*AMBIENT_SESSIONS, *HEALTH_SESSIONS, PROBE_SESSION_PREFIX + "2345-4678-89ab-000000000001"]:
            assert re.fullmatch(regex, session)
        for session in ["", "00000000-0000-4000-8000-00000000a003", "abc" + PROBE_SESSION_PREFIX, "x-liveness-probe-1"]:
            assert not re.fullmatch(regex, session)
