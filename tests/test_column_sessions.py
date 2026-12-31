from collections import Counter

import pytest

from scripts import column_sessions as m


def test_same_reports_paired_in_reverse_order():
    keys = [f"sample{i}" for i in range(42)]
    jobs = m.allocate(keys)
    assert len(jobs) == 336 and jobs == m.allocate(reversed(keys))
    sequence = list(jobs.values())
    for k in keys:
        arms = [a for name, a in sequence if name == k]
        assert sorted(arms) == sorted(a + r for a in "ABCD" for r in "12")
        assert [a[0] for a in arms[:4]] == [a[0] for a in arms[4:][::-1]]
    for position in range(4):
        counts = Counter(a for _, a in sequence[position::4])
        assert len(counts) == 8 and set(counts.values()) == {10, 11}
    with pytest.raises(ValueError):
        m.allocate(keys[:41])


def test_only_version_and_metric_pages_can_vary():
    plan = m.verified()
    tables = m.cols.verified()
    for k, case in plan["cases"].items():
        views = case["changed"]
        assert views["A"] == []
        assert set(views["C"]) == {
            int(n) for n, x in case["tools"].items() if x == "rs"
        }
        expected = set(map(int, case["tools"]))
        no_names = {p["issued"] for p in tables[k]["pages"] if not p["eligible"]}
        assert set(views["B"]) == expected - no_names
        assert set(views["D"]) == expected
        assert case["sizes"]["C"] == case["sizes"]["D"]
        assert case["sizes"]["A"] == case["sizes"]["B"]


def test_does_not_reuse_a_sent_folder(tmp_path):
    (tmp_path / m.FOLDER / "early").mkdir(parents=True)
    with pytest.raises(ValueError):
        m.execute(tmp_path, run=True)
