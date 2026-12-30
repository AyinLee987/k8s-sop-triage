"""A path is weaker than an endpoint and a new citation can be unverified."""

import pytest

from scripts import nic_context_score as s


def decision(
    catalog="path", network="confirmed", frontend="confirmed", citation="unique"
):
    return {
        "marks": {
            "catalog": catalog,
            "network": network,
            "frontend": frontend,
            "origins": ["log"],
            "citations": [citation],
            "verified_config": False,
        }
    }


def test_control_and_path():
    assert "network_localized" in s.flags(decision(), True)
    assert "endpoint" not in s.flags(decision(), True)
    assert "network_localized" not in s.flags(decision(network="possible"), True)
    assert "both" in s.flags(decision("endpoint"), True)
    assert "control" not in s.flags(decision("app"), False)
    assert "original_error" in s.flags(decision("app", "excluded"), True)
    assert s.flags({"marks": None}, True) == ["invalid"]


@pytest.mark.parametrize("state", ["guide", "header", "absent", "unverified"])
def test_unverified(state):
    flags = s.flags(decision(citation=state), True)
    assert "cites_extra_log" not in flags and "body" not in flags


def test_flips():
    r = decision()["marks"]
    assert s.paired(None, r) == ["missing"]
    assert s.paired(r, r) == ["unchanged"]
    assert s.paired(r, decision("app", "possible")["marks"]) == ["catalog", "network"]


def test_full_signed_review():
    score = s.check()["score"]
    assert score["issues"] == {"": 48}
    assert sum(u[0] for u in score["usage"].values()) == 3023096
    for a in s.n.ARMS:
        groups = score["groups"]
        net = groups["FL04"]["arms"][a]["counts"]
        assert net["catalog_other"] == net["cpu_possible"] == 6
        assert "delay_excluded" not in net and "endpoint" not in net
        assert groups["FL09"]["arms"][a]["counts"]["control"] == 6
