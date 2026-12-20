"""Check masking, comparability, source binding and the distinction between ranking and certainty."""

import json
import re

import pytest

from scripts import currency_handoff_trial as pilot


@pytest.fixture(scope="module")
def prompts():
    return pilot.materials()


@pytest.fixture()
def data(prompts, monkeypatch):
    monkeypatch.setattr(pilot, "materials", lambda: prompts)
    return json.loads(pilot._FILE.read_bytes())


def test_matched_observations_and_anonymization(prompts):
    conditions = {}
    for i, (case, group) in pilot.deck().items():
        s = prompts[i]
        assert conditions.setdefault((case, group), s) == s
        assert not re.search(
            r"\b\d{1,3}(?:\.\d{1,3}){3}\b|[0-9a-f]{8}|FL07|currencyservice-[a-z0-9]{8}", s, flags=re.ASCII
        )
        assert ("归档 #12" in s) == (group in ("pages", "joint"))
        assert (pilot._PROBE in s) == (group in ("probe", "joint"))
        assert "补充说明" not in s
    for case in range(1, 4):
        assert conditions[case, "probe"].replace(pilot._PROBE + "\n\n", "") == conditions[case, "plain"]
    assert conditions[2, "joint"].replace(pilot._PROBE + "\n\n", "") == conditions[2, "pages"]
    assert len(re.findall(r"^[FCM]\d+ ", conditions[2, "pages"], flags=re.MULTILINE)) == 186


def test_ranking_is_not_confirmation(data):
    results = pilot.summarize(data)
    assert len(results) == 8
    assert sum(r["network"] for r in results.values()) == 14
    assert sum(r["unknown"] for r in results.values()) == 2
    assert all(r["n"] == 2 and r["confirmed"] == r["X"] == 0 for r in results.values())
    assert results["r2/plain"]["network"] == 2
    assert results["r2/joint"]["network"] == 1
    assert all(r["D"] == (2 if k.endswith(("probe", "joint")) else 0) for k, r in results.items())
    assert sum(r["F"] for r in results.values()) == 5
    assert sum(r["L"] for r in results.values()) == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", True),
        ("id", -1),
        ("first", "pass"),
        ("certainty", "unknown"),
        ("codes", "DD"),
        ("codes", "DLF\n"),
        ("prompt", "0" * 64),
        ("review", "private"),
    ],
)
def test_malformed_run_rejected(data, field, value):
    data["runs"][0][field] = value
    with pytest.raises(ValueError):
        pilot.summarize(data)


def test_unknown_cannot_be_certain(data):
    data["runs"][0].update(first="unknown", certainty="confirmed")
    with pytest.raises(ValueError):
        pilot.summarize(data)


def test_missing_or_repeated_reader_rejected(data):
    data["runs"][0] = data["runs"][-1]
    with pytest.raises(ValueError):
        pilot.summarize(data)
