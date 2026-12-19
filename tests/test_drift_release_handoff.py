"""Check the fixed author reconstructions without executing expressions."""

import json

import pytest

from scripts import release_handoff as trial
from triage import decision_metadata


def test_signed_inputs_are_not_substitutable(monkeypatch):
    first = trial._sealed()
    second = trial._later()
    assert first[2] == second[1]
    assert first[0]["name"] == second[0]["name"] == "kubernetes_jq_query"
    monkeypatch.setattr(trial, "_JQ_IMAGE", "different")
    with pytest.raises(ValueError):
        trial._later()
    monkeypatch.setattr(trial, "_REV", trial._UNESCAPED)
    with pytest.raises(ValueError):
        trial._sealed()


def test_dotted_metadata_control_is_flagged_only_when_it_is_broken():
    for value, expected in ((trial._UNESCAPED, True), (trial._REV, False), (trial._IMG, False)):
        fn = {"name": "kubernetes_tabular_query", "arguments": json.dumps({**trial._SCOPE, "columns": value})}
        call = {"type": "function", "id": "fixture", "function": fn}
        assert bool(list(decision_metadata.checks(1, [(1, call)]))) == expected
