"""Check projection and draft replay with synthetic summary witnesses only."""

import json
import sys

import pytest
from test_route_witness_repro import _summary

from scripts import compact_claim_repro as compare


@pytest.fixture(autouse=True)
def trials(monkeypatch):
    rows = []
    monkeypatch.setattr(compare.trial.witnesses, "_trials", lambda: iter(rows))
    return rows


def test_compact_is_the_reader_input_and_preserves_inclusive_verdicts(trials):
    trials.append(("one", *compare.trial.witnesses._compare(_summary())))
    report = compare.reproduce()
    assert report["pairs"] == 1 and report["synthetic"]
    assert report["summary"]["only_checkout_ge"]["short_both_correct"] == 1
    for kind, comparisons in report["items"]["one"].items():
        assert len(comparisons) == 2
        for row in comparisons:
            if kind.endswith("_ge"):
                assert row["short"] == row["full"] == row["truth"]
            if row["short_draft"]:
                assert row["short"] == "no"


@pytest.mark.parametrize("bad", ["skip", "duplicate", "projection", "reader", "basis", "bounds"])
def test_replay_stops_before_writing_on_any_mismatch(tmp_path, monkeypatch, trials, bad):
    trials.append(("target", *compare.trial.witnesses._compare(_summary(orders=3, slow=10, median=200))))
    if bad == "skip":
        trials.append(("skipped", None, None))
    elif bad == "duplicate":
        trials *= 2
    elif bad == "projection":
        monkeypatch.setattr(compare.route_prompt, "compact", lambda *args: None)
    elif bad == "reader":
        monkeypatch.setattr(compare.route_trial, "_short", lambda snap: "incorrect")
    elif bad == "basis":
        preview = compare.wording.preview

        def swap(raw, plan, **options):
            draft = preview(raw, plan, **options)
            if draft and raw.get("route_count_mode") == compare.route_prompt.COMPACT_MODE:
                plan["edits"][0]["basis"] = "prompt.routes"
            return draft

        monkeypatch.setattr(compare.wording, "preview", swap)
    else:
        inspect = compare.route_review.inspect

        def change(raw, trace):
            view = inspect(raw, trace)
            if view and raw.get("route_count_mode") == compare.route_prompt.COMPACT_MODE:
                view["checks"][0]["exceptions"] = [1000, 1000]
            return view

        monkeypatch.setattr(compare.route_review, "inspect", change)
    dest = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["compact", "--out", str(dest)])
    with pytest.raises(ValueError):
        compare.main()
    assert not dest.exists()


def test_cli_counts_and_no_overwrite(tmp_path, monkeypatch, trials):
    dest = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["compact", "--out", str(dest)])
    trials.append(("none", *compare.trial.witnesses._compare(_summary(slow=0))))
    compare.main()
    existing = dest.read_bytes()
    assert json.loads(existing)["summary"]["only_checkout_ge"]["nonempty"] == 0
    with pytest.raises(SystemExit):
        compare.main()
    assert dest.read_bytes() == existing
