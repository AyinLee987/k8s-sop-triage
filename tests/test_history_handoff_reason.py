import pytest

from scripts import history_handoff_reason as r


def test_blind_codes_and_provenance():
    data = r.h.get(r.DOC)
    base = r.h.get(r.a.DOC)
    result = r.review(data, base)
    assert result["payment/verify"][2] == {"LL": 23}
    assert result["currency/verify"][2] == {"LL": 7, "MM": 7, "UU": 1}
    assert sum(sum(z[2].values()) for z in result.values()) == 56
    data["keys"]["001.1"] = "0" * 16
    with pytest.raises(ValueError):
        r.review(data, base)


def test_do_not_overwrite_disagreements():
    data = r.h.get(r.DOC)
    data["read"][data["keys"]["001.1"]] = "LM"
    assert (
        r.review(data, r.h.get(r.a.DOC))["currency/verify"][2]["LM"]
        + r.review(data, r.h.get(r.a.DOC))["currency/keep"][2]["LM"]
        == 1
    )
