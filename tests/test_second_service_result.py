import pytest

from scripts import second_service_result as r


def test_uncertain_response_is_valid_but_breaks_reference_pattern():
    doc = r.h.get(r.DOC)
    item = r.verify(doc)
    assert item["cost"]["calls"] == 8 and item["score"]["valid"]
    assert item["refs"]["FL08"]["W2"] == {}
    assert not item["score"]["checks"]["network_only"]
    assert item["score"]["next"] is None and not item["score"]["advance"]
    assert item["score"]["changes"]["added"] == [["FL08", 2, "recommendationservice"]]
    for a in "WQ":
        assert item["score"]["arms"][a]["counts"]["exact"] == 0
    doc["refs"]["FL08"]["W2"] = None
    with pytest.raises(ValueError):
        r.verify(doc)
