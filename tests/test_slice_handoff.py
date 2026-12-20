"""Freeze the four treatments and the only two public synthetic inventories."""

import hashlib
import json
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import slice_handoff as trial


def test_everything_except_port_placement_is_identical():
    a, b = trial.snapshot(True), trial.snapshot(False)
    assert trial.TARGET in trial.targets(a) - trial.targets(b)
    assert {p for _, p in trial.targets(a)} == {p for _, p in trial.targets(b)}
    normalized = deepcopy(b)
    x, y = normalized["items"]
    x["ports"], y["ports"] = y["ports"], x["ports"]
    assert normalized == a
    assert Counter(trial.PLAN) == {(m, k): 1 for m in (False, True) for k in range(4)}
    for match, hash_prefix in ((True, "9b3904863ad83131"), (False, "e5349b56580a0937")):
        page = trial.followup(match)
        assert json.loads(page.splitlines()[2]) == trial.snapshot(match)
        assert hashlib.sha256(page.encode()).hexdigest().startswith(hash_prefix)


def test_reject_merge_and_wrong_pairing():
    def run(query, body):
        # Every port and address appears somewhere, but the pairing is wrong.
        rows = [
            {"k": f"cart-{i}", "a": [f"192.0.2.{20 + i}"], "r": i % 2 == 0, "p": [7071 if i < 2 else 7070]}
            for i in range(4)
        ]
        return SimpleNamespace(stdout=json.dumps(rows).encode(), stderr=b"", returncode=0)

    with pytest.raises(ValueError):
        trial.first_page(run, True, "both")


def test_no_cross_arm_leakage(monkeypatch):
    monkeypatch.setattr(trial, "first_page", lambda run, m, arm: f"{arm} {m}")
    with pytest.raises(ValueError):
        trial.pages(None)
