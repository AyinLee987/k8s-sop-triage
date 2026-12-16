"""The policy gets counts, never the exact times used by the evaluator."""

import json
from types import SimpleNamespace

import pytest
from test_log_neighbor_repro import _API
from test_log_stages import page

from scripts import log_neighbor_trial as experiment


@pytest.fixture
def fake(monkeypatch):
    api = _API()
    source = experiment.source_trial
    loader = source.pinned
    times = api.filter_logs
    full = source.trial
    counts = {"queries": 0, "local_passes": 0}

    def filter_logs(logs, params):
        if params.start_time is not None:
            return times(logs, params)
        assert params.limit is None and params.end_time is None
        counts["local_passes"] += 1
        return logs, len(logs), False, False, 0, 0

    def trial(*args, **kwargs):
        counts["queries"] += 1
        raw = full(*args, **kwargs)
        if not raw["eligible"]:
            n = len(raw["input"])
            raw["page"] = page(n, n, 0, **raw["params"])[1]
        return raw

    monkeypatch.setattr(source, "trial", trial)
    monkeypatch.setattr(api, "filter_logs", filter_logs)
    monkeypatch.setattr(loader, "_load", lambda _: api)
    monkeypatch.setattr(loader, "install", lambda _: setattr(api, "fixed", True))
    monkeypatch.setattr(loader, "check_loaded", lambda _: None)
    return SimpleNamespace(api=api, counts=counts)


def test_equal_query_budgets_include_abstentions_and_preserve_both_tied_worlds(fake):
    data = experiment.reproduce(None)
    assert fake.counts == {"queries": 80, "local_passes": 20}
    assert data["queries_per_arm"] == 2 and data["display_limit"] == 1
    upstream = data["modes"]["upstream"]
    fixed = data["modes"][experiment.MODE]
    for mode, expected in ((upstream, 6), (fixed, 7)):
        totals = mode["totals"]
        assert totals["baseline_hits"] == 4 and totals["policy_hits"] == expected
        assert totals["cases"] == totals["decisions"] + totals["abstentions"] == 10
        assert totals["gained"] == expected - 4 and totals["lost"] == 0
        a, b = (mode["cases"]["same_bin_" + side] for side in ("left", "right"))
        assert a["buckets"] == b["buckets"] and a["decision"] == b["decision"] == "fallback"
        assert a["policy"] == a["baseline"] and b["policy"] == b["baseline"]
        assert not a["policy"]["nearest_shown"] and b["policy"]["nearest_shown"]
        assert mode["cases"]["later_cluster"]["decision"] == "fallback"
    assert upstream["cases"]["later_eviction"]["decision"] == "fallback"
    assert fixed["cases"]["later_eviction"]["policy"]["after_ms"] == 100
    text = json.dumps(data)
    assert not any(
        piece in text for piece in ("synthetic event", "timestamp_ms", "2025-", "pod_name", "private-footer")
    )


@pytest.mark.parametrize("field", ["applied", "kept", "page", "status", "eligible", "input"])
def test_no_estimate_on_a_misaligned_snapshot(fake, field):
    baseline = experiment.source_trial.trial(fake.api, (-50,), (1900,))
    change = {"applied": [0, 0], "kept": [10], "page": "other", "status": "success", "eligible": 1, "input": []}
    with pytest.raises(ValueError):
        experiment._evidence(fake.api, {**baseline, field: change[field]})


def test_corrupted_policy_cannot_take_credit_for_a_different_row(fake, monkeypatch):
    monkeypatch.setattr(
        experiment.log_neighbors, "suggest", lambda *_a, **_kw: {"before_ms": 0, "after_ms": 1000}
    )
    with pytest.raises(ValueError):
        experiment.reproduce(None)


def test_mismatched_counts_or_fallback_are_rejected(fake, monkeypatch):
    initial = experiment.source_trial.trial(fake.api, (-50,), (1900,))
    for n, flag in ((0, False), (2, True)):
        monkeypatch.setattr(
            fake.api, "filter_logs", lambda rows, params, n=n, flag=flag: (rows, n, flag, False, 0, 0)
        )
        with pytest.raises(ValueError):
            experiment._evidence(fake.api, initial)


def test_cli_checks_before_writing(fake, tmp_path, capsys):
    dest = tmp_path / "result.json"
    args = ["--source", str(tmp_path), "--out", str(dest)]
    assert experiment.main(args) == 0
    original = dest.read_bytes()
    assert json.loads(capsys.readouterr().out)["upstream"]["policy_hits"] == 6
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert dest.read_bytes() == original
