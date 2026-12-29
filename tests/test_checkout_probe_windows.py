"""Synthetic nested scrapes. No published counters or client records are needed."""

import json
from types import SimpleNamespace

import pytest

from experiments.business.checkout_probe_pair import PODS
from scripts import checkout_probe_windows as trial


def reading(side, n, slow=None):
    if slow is None:
        slow = n if side == "P" else 0
    return {
        "namespace": "copy",
        "pod": PODS[side],
        "container": "server",
        "uid": side,
        "epoch": "1",
        "count": n,
        "inf": n,
        "le": n - slow,
        "total": (n - slow) * 0.01 + slow * 0.20,
        "success": n,
        "failed": None,
        "unknown": None,
    }


def samples(stage):
    def page(at, count):
        return {
            "at": (stage - 1) * 100 + at,
            "took": 0.1,
            "values": {s: reading(s, 20 * stage + count) for s in "ABTPXQ"},
        }

    base = {"stage": stage, "before": page(0, 0), "after": page(75, 8)}
    extra = {
        "stage": stage,
        "pages": [dict(page(at, n), lag=0) for at, n in [(8, 1), (53, 5), (68, 7)]],
    }
    return extra, base


@pytest.fixture
def study(monkeypatch):
    pairs = [samples(i) for i in range(1, 14)]
    data = {"windows": [base for _, base in pairs]}
    extra = [x for x, _ in pairs[6:]]

    # Isolate the nested counters from the checkout client's evolving log format.
    def replay(arg):
        assert arg is data

    monkeypatch.setattr(trial.study, "replay", replay)
    return extra, data


def test_assess_propagates_outer_record_rejection(study, monkeypatch):
    def invalid(_):
        raise ValueError("unverified parent")

    monkeypatch.setattr(trial.study, "replay", invalid)
    with pytest.raises(ValueError, match="unverified parent"):
        trial.assess(*study)


def test_clock_trial_rejection_never_retries_legacy(study, monkeypatch):
    _, data = study
    data["check"] = {"clocks": None}

    def invalid(arg):
        assert arg is data
        raise ValueError("bad clocks")

    monkeypatch.setattr(trial, "_clock_trial", lambda: SimpleNamespace(replay=invalid))
    with pytest.raises(ValueError, match="bad clocks"):
        trial.assess(*study)


def test_cli_checks_dual_clock_parent_and_uses_its_export(study, monkeypatch, capsys):
    extra, data = study
    data["check"] = {"clocks": []}
    seen = []

    def path(obj):
        return SimpleNamespace(read_text=lambda *, encoding: json.dumps(obj))

    clock = SimpleNamespace(SOURCE=path(data), replay=seen.append)
    monkeypatch.setattr(trial, "FILE", path(extra))
    monkeypatch.setattr(trial, "_clock_trial", lambda: clock)
    trial.main()
    assert seen == [data]
    assert json.loads(capsys.readouterr().out)["45"]["matching"] == 7


def test_cli_rejects_duplicate_page_key(monkeypatch):
    bad = SimpleNamespace(read_text=lambda *, encoding: '[{"at":100,"at":101}]')
    monkeypatch.setattr(trial, "FILE", bad)
    with pytest.raises(ValueError, match="duplicate key"):
        trial.main()


def test_seven_windows_count_six_physical_targets_once(study):
    result = trial.assess(*study)
    assert result.keys() == {45, 60, 15}
    for sec, count, usable in [(45, 4, 7), (60, 6, 7), (15, 2, 0)]:
        assert result[sec] == {
            "available": 7,
            "missing": 0,
            "all_usable": usable,
            "matching": usable,
            "skipped": 7 - usable,
            "counts": {count: 42},
            "per_instance": dict.fromkeys("ABTPXQ", usable),
            "span_s": [sec, sec],
        }


@pytest.mark.parametrize(("index", "intact"), [(0, 15), (1, 60), (2, 45)])
def test_missing_page_only_removes_intervals_that_use_it(study, index, intact):
    extra, _ = study
    for row in extra:
        row["pages"][index] = {"miss": "late"}
    result = trial.assess(*study)
    assert result[intact]["available"] == 7
    for sec in {45, 60, 15} - {intact}:
        row = result[sec]
        assert row["available"] == row["all_usable"] == row["matching"] == 0
        assert row["missing"] == row["skipped"] == 7
        assert row["counts"] == {} and row["span_s"] == []
        assert row["per_instance"] == dict.fromkeys("ABTPXQ", 0)


@pytest.mark.parametrize("n", [0, 3])
def test_flat_or_short_delta_is_observed_but_not_usable(study, n):
    extra, _ = study
    first, second, _ = extra[0]["pages"]
    second["values"]["T"] = reading("T", first["values"]["T"]["count"] + n)
    result = trial.assess(*study)
    early = result[45]
    assert early["counts"] == {n: 1, 4: 41}
    assert early["available"] == 7 and early["missing"] == 0
    assert early["all_usable"] == early["matching"] == 6
    assert early["per_instance"]["T"] == 6 and early["per_instance"]["P"] == 7
    assert result[60]["matching"] == 7


def test_resolved_last_interval_can_disagree_with_the_outer_window(study):
    extra, data = study
    # Four late slow checks out of twenty are fast overall but slow in the last 15 s.
    for item, base in zip(extra, data["windows"][6:], strict=True):
        for s in "ABTPXQ":
            late = 4 if base["stage"] == 13 and s == "T" else None
            n = base["before"]["values"][s]["count"]
            item["pages"][1]["values"][s] = reading(s, n + 15)
            item["pages"][2]["values"][s] = reading(s, n + 19, late)
            base["after"]["values"][s] = reading(s, n + 20, late)
    result = trial.assess(*study)
    assert result[15]["all_usable"] == 7 and result[15]["matching"] == 6
    assert result[15]["skipped"] == 0
    assert result[45]["matching"] == 7
    assert result[60]["all_usable"] == 6  # 4/18 is mixed, despite sufficient samples.


@pytest.mark.parametrize(("slow", "usable"), [(1, True), (2, False), (4, True)])
def test_inclusive_slow_and_fast_cutoffs(slow, usable):
    extra, base = samples(7)
    first, second, third = extra["pages"]
    n = first["values"]["Q"]["count"]
    second["values"]["Q"] = reading("Q", n + 5, slow)
    third["values"]["Q"] = reading("Q", n + 6, slow)
    base["after"]["values"]["Q"] = reading("Q", n + 7, slow)
    detail = trial.window(extra, base)[45]["details"]["Q"]
    assert detail["n"] == 5 and detail["slow"] == slow
    assert detail["usable"] is usable


def test_lag_and_read_duration_at_inclusive_limits(study):
    extra, _ = study
    middle = extra[0]["pages"][1]
    middle.update(at=middle["at"] + 1, lag=1, took=2)
    result = trial.assess(*study)
    assert result[45]["span_s"] == [45, 46]
    assert result[60]["span_s"] == [60, 60]
    assert result[15]["span_s"] == [14, 15]


@pytest.mark.parametrize("missing", [None, 0, 1, 2])
def test_lag_must_agree_with_observed_intervals(missing):
    extra, base = samples(7)
    if missing is not None:
        extra["pages"][missing] = {"miss": "late"}
    # All raw spacing and individual lags are plausible in isolation.
    extra["pages"][0 if missing == 2 else 2]["lag"] = 0.5
    with pytest.raises(ValueError):
        trial.window(extra, base)


def test_clock_skew_allowance_and_lag_difference_after_missing_page():
    extra, base = samples(7)
    first, _, last = extra["pages"]
    extra["pages"][1] = {"miss": "late"}
    first.update(lag=0.8, at=first["at"] + 0.8)
    last.update(lag=0.2, at=last["at"] + 0.25)
    results = trial.window(extra, base)
    assert results[60]["duration"] == pytest.approx(59.45)
    assert results[45] is results[15] is None
    last["at"] += 0.001
    with pytest.raises(ValueError):
        trial.window(extra, base)


def test_no_pages_keeps_all_seven_in_the_denominator(study):
    extra, _ = study
    for x in extra:
        x["pages"] = [{"miss": "inactive"} for _ in range(3)]
    for summary in trial.assess(*study).values():
        assert summary["available"] == summary["matching"] == 0
        assert summary["skipped"] == summary["missing"] == 7
        assert summary["counts"] == {}


@pytest.mark.parametrize(
    "change",
    [
        lambda x: x.pop(),
        lambda x: x[0].update(stage=6),
        lambda x: x[0]["pages"].pop(),
        lambda x: x[0]["pages"].__setitem__(1, {"miss": "  "}),
        lambda x: x[0]["pages"][1].update(miss="late"),
        lambda x: x[0]["pages"][1].update(lag=-0.01),
        lambda x: x[0]["pages"][1].update(lag=1.001),
        lambda x: x[0]["pages"][1].update(lag=True),
        lambda x: x[0]["pages"][1].update(took=0),
        lambda x: x[0]["pages"][1].update(took=2.001),
        lambda x: x[0]["pages"][1].update(at=654.06),
        lambda x: x[0]["pages"][1]["values"].pop("X"),
    ],
)
def test_schedule_and_page_shape_rejected(study, change):
    change(study[0])
    with pytest.raises(ValueError):
        trial.assess(*study)


@pytest.mark.parametrize(("i", "at"), [(0, 600.1), (2, 674.9)])
def test_outer_scrapes_must_not_touch_even_with_other_pages_missing(i, at):
    extra, base = samples(7)
    for j, page in enumerate(extra["pages"]):
        if i == j:
            page["at"] = at
        else:
            extra["pages"][j] = {"miss": "late"}
    with pytest.raises(ValueError):
        trial.window(extra, base)


def test_nonadjacent_pages_still_checked_when_middle_is_missing():
    extra, base = samples(7)
    extra["pages"][1] = {"miss": "late"}
    extra["pages"][2]["at"] += 1.1
    with pytest.raises(ValueError):
        trial.window(extra, base)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("uid", "B"),
        ("pod", PODS["B"]),
        ("epoch", "2"),
        ("container", "other"),
        ("namespace", "other"),
        ("failed", 1),
        ("unknown", 1),
        ("le", 146),
        ("inf", 144),
        ("success", 144),
        ("total", 1.1),
        ("total", 2.3),
    ],
)
def test_unbound_identity_or_inconsistent_middle_counter(key, value):
    extra, base = samples(7)
    extra["pages"][1]["values"]["A"][key] = value
    with pytest.raises(ValueError):
        trial.window(extra, base)


@pytest.mark.parametrize(("index", "count"), [(0, 139), (1, 140), (2, 149)])
def test_counter_reset_including_outer_gaps_is_rejected(index, count):
    extra, base = samples(7)
    extra["pages"][index]["values"]["A"] = reading("A", count)
    with pytest.raises(ValueError):
        trial.window(extra, base)
