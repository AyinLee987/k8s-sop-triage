"""Only new combinations receive fresh grades. Always use an untouched primary."""

from collections import Counter

import pytest

from scripts import symptom_joint as j


def test_variants_are_a_complete_ordered_factorial():
    assert j.variants([]) == [()]
    assert j.variants([2]) == [(), (2,)]
    assert j.variants([2, 3]) == [(), (2,), (3,), (2, 3)]
    with pytest.raises(ValueError):
        j.variants([1, 2])


def test_exact_partition_across_both_blind_reads():
    old = j.prev.readings()
    todo = j.design()
    assert Counter(len(v) for v in j.all_versions().values()) == {1: 51, 2: 23, 4: 10}
    pairs = {(s, tuple(m), rep) for s, m, rep in todo.values()}
    assert len(pairs) == 34 and not old.keys() & pairs
    assert pairs | old.keys() == {
        (s, v, r) for s, vs in j.all_versions().items() for v in vs for r in (1, 2)
    }
    assert all(m and (s, m, 3 - r) in pairs for s, m, r in pairs)
