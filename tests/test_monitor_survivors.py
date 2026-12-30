"""Each comparison changes either a controlled repair or the reminder."""

from collections import Counter

import pytest

from scripts import monitor_survivors as s


def test_targets():
    f = s.m.FOCUS
    assert [
        s.anchors((f, i, j))[0][:1]
        for i, j in [(0, 0), (1, 0), (2, 0), (2, 1), (2, 2), (2, 3)]
    ] == [(23,), (27,), (45,), (70,), (73,), ()]
    assert s.anchors((f, 1, 2)) == ((27, 73), (23, 45, 70))
    assert sum(not s.anchors(k)[0] for k in s.variants()) == 3
    with pytest.raises(ValueError):
        s.anchors((s.OTHERS[0], 1, 1))


def test_inputs():
    data = s.papers()
    for (k, i, j), p in data.items():
        base = data[k, 0, 0]
        assert all(p[x] == base[x] for x in ("ticket", "meta", "rows"))
        assert (
            s.prompt(p, "check").replace(s.REMINDER + "\n", "")
            == s.prompt(p, "open")
            == s.m.prompt(p, "C")
        )
        if j:
            earlier = data[k, i, j - 1]["text"]
            diffs = [
                n
                for n, (a, b) in enumerate(
                    zip(earlier.splitlines(), p["text"].splitlines(), strict=True), 1
                )
                if a != b
            ]
            assert diffs == [s.LINES[k][j - 1]]
    assert not any(
        w in s.REMINDER
        for w in ("下单", "CPU", "ms", "配额", "查询", "23", "时间窗", "165")
    )


def test_paired_run():
    q = s.prepare()
    assert s.h.digest(q.seal()) == s.SIGN and q.model == "gpt-6.2-sol"
    assert Counter(map(tuple, q.jobs.values())) == Counter(
        (*k, a, r) for k in s.variants() for a in s.ARMS for r in (1, 2)
    )
    assert q.decode("001", {"findings": []}) == []
    assert set(Counter(q.prompts.values()).values()) == {2}
