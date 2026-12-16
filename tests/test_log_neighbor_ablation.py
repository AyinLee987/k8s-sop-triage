"""Guard against giving query direction credit for width or clock resolution."""

import json

import pytest
from test_log_neighbor_trial import fake as fake  # noqa: PLC0414 - register the shared fixture

from scripts import log_neighbor_ablation as study


def test_per_request_comparisons_distinguish_same_totals_from_same_hits(fake, tmp_path, monkeypatch, capsys):
    groups = study.controls._groups(1)
    monkeypatch.setattr(study.controls, "_groups", lambda _: groups)
    dest = tmp_path / "comparison.json"
    args = ["--source", str(tmp_path), "--out", str(dest)]
    assert study.main(args) == 0
    original = dest.read_bytes()
    data = json.loads(original)
    assert data["queries_per_arm"] == 2 and data["synthetic"] is True
    assert fake.counts == {"queries": 260, "local_passes": 20}
    up, ms = (data["modes"][name]["pinned"] for name in ("upstream", study.MODE))
    assert json.loads(capsys.readouterr().out)["upstream"]["policy"] == 6
    assert up["comparisons"]["wide"]["hits"] == up["comparisons"]["request_short"]["hits"] == 4
    assert up["comparisons"]["request_short"]["control_only"] == 1
    assert up["comparisons"]["wide"]["control_only"] == 0
    for row in up["cases"].values():
        assert row["request_short"]["requested_ms"] == [100, 100]
        assert row["request_short"]["expanded_ms"] == [1000, 0]
    for row in ms["cases"].values():
        assert row["request_short"] == row["short"]
        assert row["policy"]["hit"] == row["short"]["hit"] == row["same_width_both"]["hit"]
    assert ms["comparisons"]["policy"]["hits"] == 7
    assert not any(word in original for word in (b"synthetic event", b"private-footer", b"2025-", b"pod_name"))
    with pytest.raises(SystemExit):
        study.main(args)
    assert dest.read_bytes() == original


@pytest.mark.parametrize("unit,action_count,expected", [(1, 24, 7893), (1000, 3, 7315)])
def test_best_constant_search_can_also_find_real_losses(unit, action_count, expected):
    result = study._matrix(study.controls._groups(4), 1, unit)
    assert result["count"] == 10625 and result["constant_actions"] == action_count
    comparisons = result["comparisons"]
    assert comparisons["policy"]["hits"] == expected
    assert comparisons["wide"]["hits"] == 6630
    assert comparisons["same_direction_wide"]["hits"] == 7315
    assert comparisons["wide"]["control_only"] == 0
    assert comparisons["simple"]["policy_only"] == 0
    assert comparisons["simple"]["hits"] == (8076 if unit == 1 else 7432)
    for arm in comparisons.values():
        assert arm["hits"] == arm["both"] + arm["control_only"]
        assert arm["both"] + arm["policy_only"] == expected
        assert arm["neither"] + arm["control_only"] + expected == result["count"]
    if unit == 1:
        assert comparisons["same_width_both"] == comparisons["policy"]
        assert result["best_constant_ms"] == [[1000, 101]]
        assert comparisons["best_constant"] == {
            "hits": 7044,
            "both": 6666,
            "neither": 2354,
            "policy_only": 1227,
            "control_only": 378,
        }
    else:
        assert comparisons["same_width_both"] == comparisons["wide"] == comparisons["best_constant"]
        assert result["best_constant_ms"] == [[1000, 1000]]


@pytest.mark.parametrize("limit,expected", [(1, 685), (2, 107), (3, 8), (4, 0)])
def test_upstream_gains_require_eviction_and_ms_direction_adds_no_rows(limit, expected):
    seen = study.controls._seen
    left, right = study.controls._LEFT, study.controls._RIGHT
    count = 0
    delta = [0, 0]
    for key, batches in study.controls._groups(4).items():
        summary = {"before": list(key[:5]), "after": list(key[5:])}
        up = study._options(summary, limit, 1000)
        ms = study._options(summary, limit, 1)
        for batch in batches:
            stamps, _ = batch
            # The forward extra rows admitted by rounding can evict the closest
            # backward row. Extra backward rows cannot push out a forward row.
            extra = bool(key[0] and not key[5] and key[6] >= limit)
            assert seen(batch, *up["policy"], limit) - seen(batch, *up["wide"], limit) == int(extra)
            count += extra
            for index, arms in enumerate((up, ms)):
                gain = seen(batch, *arms["simple"], limit) - seen(batch, *arms["policy"], limit)
                assert gain >= 0
                delta[index] += gain
            a, b = ms["policy"]
            c, d = ms["same_width_both"]
            assert [t for t in stamps if left - a <= t <= right + b] == [
                t for t in stamps if left - c <= t <= right + d
            ]
    assert count == expected
    assert delta == [[117, 183], [9, 52], [0, 5], [0, 0]][limit - 1]


@pytest.mark.parametrize("failure", ["page", "params", "applied"])
def test_different_prefix_or_unrepresentable_window_cannot_be_scored(fake, monkeypatch, failure):
    original = study.capture.trial
    calls = 0

    def change(*args, **kwargs):
        nonlocal calls
        calls += 1
        data = original(*args, **kwargs)
        if calls == (3 if failure == "applied" else 2):
            data[failure] = None if failure != "applied" else [0, 1000]
        return data

    monkeypatch.setattr(study.capture, "trial", change)
    with pytest.raises(ValueError):
        study._pinned(fake.api, 1000)
