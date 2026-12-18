"""Check only synthetic expressions against Python search. Never execute archived expressions."""

import re
import sys

import pytest


@pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="Offline syntax audit is pinned to Python 3.12")
def test_every_claimed_witness_really_survives_both_predicates():
    import log_filter_witness_audit as audit

    positives = (
        (r"rpc\.(timeout|unavailable)", r"rpc\.unavailable|healthz"),
        ("queue .*failed", "example"),
        (r"^[ab][A-Z]\d+\s[0-9]{2}", "not-this"),
        (r"host:(cache|db)", r"host:db|log\{"),
        (r"error|warning", "warning"),
        (r"rate .+ sample", "idle"),
    )
    for inc, exc in positives:
        assert audit.witness(inc, exc)
        sample = audit._sample(audit.parser.parse(inc, re.IGNORECASE))
        assert re.search(inc, sample, re.IGNORECASE)
        assert not re.search(exc, sample, re.IGNORECASE)
    for inc, exc in (
        (r"rpc\.(timeout|unavailable)", r"RPC\.TIMEOUT|RPC\.UNAVAILABLE"),
        ("query", "QUERY"),
        ("query", "q.ery"),
        ("query", "q||u"),
        ("", "q"),
        (r"(query)\1", "cache"),
        ("[", "filter"),
        ("[^^]", "cache"),
        ("(?=foo)", "cache"),
        ("(?i:foo)", "cache"),
        ("x" * 513, "y"),
    ):
        assert not audit.witness(inc, exc)
