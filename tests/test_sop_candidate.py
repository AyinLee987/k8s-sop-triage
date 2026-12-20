from hashlib import sha256

import pytest

from scripts import sop_candidate as change
from scripts.sop_exposure import ROOT, library


def _original():
    return (ROOT / change.NAME / "SKILL.md").read_text(encoding="utf8")


def _snapshot():
    return {path.parent.name: sha256(path.read_bytes()).digest() for path in ROOT.glob("boutique-*/SKILL.md")}


def test_review_scope_and_no_op():
    before = _snapshot()
    assert len(before) == 12 and "boutique-paymentservice" in before
    assert change.preview("original") == ""
    original = _original()
    for arm, scope in [("read", {54}), ("judge", {20, 57, 70, 71, 79}), ("both", {20, 54, 57, 70, 71, 79})]:
        after = change.candidate(original, arm)
        delta = {
            i
            for i, (a, b) in enumerate(zip(original.splitlines(True), after.splitlines(True), strict=True), 1)
            if a != b
        }
        assert delta == scope
        diff = change.preview(arm)
        assert diff.count("+++ b/") == diff.count("--- a/") == 1
        assert "boutique-shippingservice/SKILL.md" in diff
        assert "boutique-paymentservice/SKILL.md" not in diff
    assert _snapshot() == before
    assert "侧未发现故障证据" in library()["boutique-paymentservice"]


def test_no_patch_on_drift_or_double_application():
    text = _original()
    for drift in (text + " ", text.replace("50051", "5051", 1), change.candidate(text, "both")):
        with pytest.raises(ValueError):
            change.candidate(drift, "both")


def _slice(ready):
    return {
        "metadata": {"name": "shippingservice-demo", "creationTimestamp": "2026-01-01T12:00:00Z"},
        "addressType": "IPv4",
        "ports": [{"port": 50051, "protocol": "TCP"}],
        "endpoints": [{"addresses": ["192.0.2.1"], "conditions": {"ready": ready}}],
    }


def _wide_fields(obj):
    # Inputs of the v1.34.0 upstream table printer for a single endpoint at fixed age.
    return (obj["metadata"], obj["addressType"], obj["ports"], obj["endpoints"][0]["addresses"])


def test_same_table_allows_opposite_conditions():
    a, b = _slice(True), _slice(False)
    assert _wide_fields(a) == _wide_fields(b)
    assert a["endpoints"][0]["conditions"]["ready"] != b["endpoints"][0]["conditions"]["ready"]
    for arm in change.ARMS:
        text = change.candidate(_original(), arm)
        line = text.splitlines()[53]
        assert ("-o yaml" in line and "conditions.ready" in line) == (arm in {"read", "both"})
        assert ("-o wide" in line) == (arm in {"original", "judge"})
        assert ("本服务侧通路正常" in text) == (arm in {"original", "read"})
        assert ("故障不在 shippingservice" in text) == (arm in {"original", "read"})
        assert ("调用路径和故障归属未确认" in text) == (arm in {"judge", "both"})
