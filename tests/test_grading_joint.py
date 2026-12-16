"""Joint feasibility of legacy V4 grades. Synthetic blind IDs only."""

from copy import deepcopy
from itertools import product

import pytest
from test_compare_grades import index, packet, sample
from test_review_audit import sample as review_sample

from scripts import compare_grades as compare
from scripts import review_audit
from triage.grading import FATES, cause_fate


@pytest.fixture(autouse=True)
def sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(compare, "REPO", tmp_path)


@pytest.mark.parametrize("manifest", [True, False])
def test_two_individually_feasible_graders_may_disagree_on_a_fixed_reference(manifest, capsys):
    key, rows, ledger = sample(repeats=1, manifest=manifest)
    a = packet(key, rows)
    rows[0]["causes"][1]["fate"] = "机制没定"
    rows[0].update({"pass": False, "verdict": "部分"})
    b = packet(key, rows, "second")
    index(ledger)
    original = [f.read_bytes() for f in (a, b)]
    for first, second in ((a, b), (b, a)):
        left, lk = compare.load(first)
        right, rk = compare.load(second)
        assert lk == rk
        with pytest.raises(ValueError, match="across graders"):
            compare.compare(left, right)
        with pytest.raises(SystemExit) as exc:
            compare.main([str(first), str(second)])
        assert exc.value.code == 2
        captured = capsys.readouterr()
        assert not captured.out and "inconsistent decidability across graders" in captured.err
        assert all(k not in captured.err for k in ("XX45", "never echo", "cause cells"))
    assert original == [f.read_bytes() for f in (a, b)]


def test_different_explanations_can_have_opposite_pass_flags_under_a_common_reference(capsys):
    key, rows, ledger = sample()
    a = packet(key, rows)
    rows[1]["causes"][0].update(mechanism="如实未定", fate="机制没定")
    rows[1].update({"pass": False, "verdict": "部分"})
    rows[1]["causes"].reverse()
    b = packet(key, rows[::-1], "second")
    index(ledger)
    compare.main([str(a), str(b)])
    out = capsys.readouterr().out
    assert "pass agree 1/2" in out and "cause cells agree 7/8" in out


def _legacy_choices():
    reference = tuple(product((False, True), repeat=2))
    choices = []
    for a, b in product(("对", "如实未定"), repeat=2):
        for decision in (True, False):
            compatible = {
                required
                for required in reference
                if all(not must or label == "对" for label, must in zip((a, b), required, strict=True))
                == decision
            }
            if compatible:
                choices.append(((a, b), decision, compatible))
    profiles = []
    for first, second in product(choices, repeat=2):
        valid = first[2] & second[2]
        if not valid:
            continue
        key, rows, _ = sample()
        for row, (values, passed, _) in zip(rows, (first, second), strict=True):
            for cause, label in zip(row["causes"], values, strict=True):
                cause.update(mechanism=label, fate="找到" if label == "对" or passed else "机制没定")
            row.update(
                {"pass": passed, "strict_pass": values == ("对", "对"), "verdict": "通过" if passed else "部分"}
            )
            compare._labels(row, key[row["run"]])
        compare._check_repeats(rows, key)
        profiles.append(({r["run"]: r for r in rows}, valid))
    return profiles


def test_every_pair_of_two_cause_two_repeat_uncertainty_profiles():
    profiles = _legacy_choices()
    compatible = incompatible = 0
    for (a, first), (b, second) in product(profiles, repeat=2):
        if first & second:
            assert compare.compare(a, b)
            compatible += 1
        else:
            with pytest.raises(ValueError, match="across graders"):
                compare.compare(a, b)
            incompatible += 1
    assert compatible > incompatible > 0


def test_review_accepts_and_counts_misattribution_separately_from_a_miss():
    grades, key, names = review_sample()
    for row in grades:
        row["causes"].insert(0, {"cause": "FL02#2", "fate": "判给别处", "location": "错", "mechanism": "-"})
        row["pass"] = False
    grades[1]["causes"][0]["fate"] = "漏掉"
    saved = deepcopy(grades)
    mapped = review_audit.match(grades, key, names)
    rows = [
        {"name": name[:-5], "state": "review", "editable": False, "checks": set(), **mapped[name]}
        for name in names
    ]
    report = review_audit.report(rows)
    assert grades == saved
    assert "4 项中找到 2 项" in report and "漏掉 1 项，判给别处 1 项" in report
    assert "找到、判给别处" in report and "找到、漏掉" in report
    assert "敏感" not in report and "sensitive text" not in report


def test_fate_only_legacy_rows_do_not_imply_unknown_location_or_mechanism():
    for label in FATES:
        assert cause_fate({"fate": label}, allow_fate_only=True) == label
        with pytest.raises(ValueError):
            cause_fate({"fate": label})
        for k in ("location", "mechanism"):
            with pytest.raises(ValueError):
                cause_fate({k: "对", "fate": label}, allow_fate_only=True)


@pytest.mark.parametrize(
    "loc,mech,fate",
    [
        ("对", "对", "漏掉"),
        ("对", "对", "判给别处"),
        ("对", "对", "位置没定"),
        ("对", "对", "机制没定"),
        ("错", "-", "找到"),
        ("错", "-", "机制没定"),
        ("没定", "对", "找到"),
    ],
)
def test_explicit_fate_conflicts_fail_both_consumers(loc, mech, fate):
    fields = {"location": loc, "mechanism": mech, "fate": fate}
    key, rows, _ = sample()
    rows[0]["causes"][0].update(**fields)
    with pytest.raises(ValueError, match="fate"):
        compare.load(packet(key, rows))
    grades, blind, names = review_sample()
    grades[0]["causes"][0].update(**fields)
    with pytest.raises(ValueError, match="fate"):
        review_audit.match(grades, blind, names)
