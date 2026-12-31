import pytest

from scripts import skip_live_input as s


def evidence():
    target = "checkoutservice"
    row = {
        "service": target,
        "container": "main",
        "mode": "grpc",
        "success": 12,
        "failed": 0,
        "unknown": 0,
        "status": "ok",
        "slow": 12,
    }
    raw = {"rows": [row]}
    base = {"rows": [{**row, "slow": 0}], "interval_s": 165}
    links, clocks = {}, {}
    old = [[[target], "primary", "network"]]
    for w in ("healthy", "incident"):
        links[w] = {}
        clocks[w] = {"margins": {"lead": 5}, "tcp": {}}
        for k in s.audit.old.fx.PORTS:
            slow = 12 if w == "incident" and k == target else 0
            t = 200.1 if slow else 0.14
            links[w][k] = {
                "fast": 12 - slow,
                "slow": slow,
                "unknown": 0,
                "connect_median_ms": t,
                "rtt_median_ms": t,
                "retransmitted": 0,
            }
            clocks[w]["tcp"][k] = {"median_ms": t, "success": 12, "failed": 0}
    return {
        "original": old,
        "choices": {"slow": [target], "failed": []},
        "probe": raw,
        "baseline": base,
        "before": {"failed": [], "slow": []},
        "access": {"leak": False},
        "observed": {"passed_to_grader": True, "queries": {"calls": 4}},
        "cues": {"calls": 4},
        "connections": links,
        "clocks": clocks,
        "eligible": True,
        "decision": s.audit.skip.decide(old, [target], (target, "network")),
    }


def test_recompute_ignores_truth_and_rejects_changed_decision():
    r = evidence()
    assert not s.route(r)["send"]["C"]
    r["decision"]["send"]["C"] = True
    with pytest.raises(ValueError):
        s.route(r)


def test_must_match_measured_window_and_probe_rows():
    r = evidence()
    r["probe"]["rows"][0]["slow"] = 9
    with pytest.raises(ValueError):
        s.route(r)
    r = evidence()
    r["clocks"]["incident"]["tcp"]["adservice"]["failed"] = 1
    with pytest.raises(ValueError):
        s.route(r)
    r = evidence()
    r["connections"]["healthy"] = None
    r["clocks"]["healthy"] = {"type": "missing"}
    r["decision"] = s.audit.skip.decide(r["original"], r["choices"]["slow"], None)
    with pytest.raises(ValueError):
        s.route(r)
    r["eligible"] = False
    assert s.route(r)["direction"] is None
