"""A monetary timing review card exposes offsets and event types only."""

import json
from copy import deepcopy

import pytest
from test_currency_draft import bound
from test_currency_timing import HOME_ID, MONEY, PRIVATE, currency, example

from scripts import currency_card as cli
from triage import currency_card as cc


@pytest.mark.parametrize("reverse", [True, False])
def test_project_verified_rows_without_free_text(reverse):
    raw = bound(reverse=reverse)
    original = deepcopy(raw)
    d = cc.card(raw)
    assert raw == original
    assert set(d) == {"unit", "events", "scope", "citations"}
    assert d["unit"] == "ms"
    assert all(set(r) == {"ref", "source", "event", "printed"} for r in d["events"])
    times = {r["ref"]: r["printed"] for r in d["events"]}
    assert times == {
        "F1": 0,
        "F2": 225,
        "F3": 1007,
        "F4": 1225,
        "C1": 1,
        "C2": 217,
        "M1": 5,
        "M2": 215,
        "M3": 220,
        "M4": 1008,
        "M5": 1013,
        "M6": 1219,
    }
    assert d["citations"]["home"]["claimed_printed"] == 1220
    assert d["citations"]["home"]["claimed_delay_ms"] == 213
    assert d["citations"]["order"]["home_specified"] is False
    assert d["citations"]["order"]["gap_ms"] == 210
    assert d["scope"]["shared_rpc_id"] is False
    assert d["scope"]["clock_offsets_known"] is False
    wire = json.dumps(d)
    for excluded in [
        HOME_ID[:8],
        "private",
        PRIVATE,
        "@",
        "2027-02",
        "Getting supported",
        "hostname",
        "transaction_id",
    ]:
        assert excluded not in wire


def test_suppress_unbound_and_unexpected_join_information(monkeypatch):
    assert cc.card(example()) is None
    raw = bound([(MONEY, [currency(1400) | {"rpc_id": "extra"}])])
    assert cc.card(raw) is None
    original = cc.currency_timing._read

    def trace(*args):
        rows = original(*args)
        if args[-1] == MONEY and rows:
            rows[0].data["trace_id"] = "extra"
        return rows

    monkeypatch.setattr(cc.currency_timing, "_read", trace)
    assert cc.card(bound()) is None


@pytest.mark.parametrize("bad", ["snapshot", "duplicate", "no_card", "cohort"])
def test_no_export_if_snapshot_or_selection_is_not_unique(monkeypatch, bad):
    from pathlib import Path

    files = [Path(name) for name in cli.trajectory_cost.FILES]
    monkeypatch.setattr(cli.trajectory_cost, "sources", lambda src: files[1:] if bad == "cohort" else files)
    monkeypatch.setattr(cli.holmes_io, "read_payload", lambda p: json.dumps({"key": p.name}).encode())
    monkeypatch.setattr(cli.trajectory_cost, "audit", lambda raw: ({"total_tokens": 1}, None))
    seen = []

    def card(raw):
        seen.append(raw["key"])
        if bad == "duplicate" or (bad != "no_card" and len(seen) == 1):
            return {"unit": "ms"}
        return None

    def check(screens, digests, *, verify_snapshot):
        assert len(seen) == len(files) == len(digests) == len(screens)
        assert verify_snapshot and set(digests) == set(seen)
        if bad == "snapshot":
            raise ValueError("mismatch")

    monkeypatch.setattr(cc, "card", card)
    monkeypatch.setattr(cli.review_queue_audit, "checked_grades", check)
    with pytest.raises(ValueError):
        cli.collect()
