import pytest

from scripts import rpc_bucket_handoffs as t
from scripts import rpc_handoff_run as run


def test_ambiguity_witnesses():
    data = run.material()
    keys = t.verify(data)
    assert len(keys) == 20
    assert sum(s == "unknown" for row in keys for s, _, _ in row) == 44
    for row in keys:
        for state, (lo, hi), counts in row:
            if state == "unknown":
                assert lo <= counts[0] <= 96 < counts[1] <= hi
            else:
                assert state in ("yes", "no") and counts is None


def test_only_order_varies(tmp_path):
    f = tmp_path / "sealed"
    run.enroll(f, t)
    data, tickets = run.inputs(f, t)
    assert len(tickets) == 20
    with pytest.raises(ValueError):
        run.inputs(f)
    for slot, spec in t.design().items():
        i, first = spec
        record = data[i - 1]
        screens = t.pages(record, first)
        other = t.pages(record, "coverage" if first == "bucket" else "bucket")
        assert screens == [other[0], other[2], other[1]]
        initial, replies = t.request(record, spec, tickets[slot])
        assert t.LAST not in initial
        assert t.COVER not in initial and screens[0] in initial
        assert [x["ticket"] for x in replies] == tickets[slot]
        assert replies[-1]["text"] == t.LAST
        for j, reply in enumerate(replies[:2], 1):
            assert screens[j] in reply["text"]
            assert screens[3 - j] not in reply["text"]
            assert t.LAST not in reply["text"]
            assert tickets[slot][j] in reply["text"]


def test_check_an_individual_explanation_against_all_bins():
    # Post-run audit of a justification. Keep it separate from the scored
    # header: either feasible set of counts still supports "unknown".
    record = run.material()[8]
    n, cs, m, ss = t.histogram(record, t.b.EXTRA)
    assert (n, m) == (192, 384)
    slots = (m - ss[50], ss[50] - ss[100], ss[100] - ss[250], ss[250])
    assert slots == (74, 31, 14, 265)
    for amounts, possible in [((36, 9), False), ((31, 14), True)]:
        for last, excess in [(380, 10), (300, 147)]:
            a, b = amounts
            pairs = (
                [(130, 90)] * a
                + [(180, 150)] * b
                + [(130, 50)] * 10
                + [(400, last)] * 137
            )
            assert len(pairs) == n
            assert all(c >= s > 0 for c, s in pairs)
            assert cs == t.b.above([c * t.rpc.MS for c, _ in pairs], t.b.EXTRA)
            assert sum(c - s > 50 for c, s in pairs) == excess
            used = [10, a, b, 137]
            assert (
                all(count <= cap for count, cap in zip(used, slots, strict=True))
                == possible
            )


def test_two_additional_examples_discovered_in_rationale_review():
    # Same scene, reversed screen order. There are only 119 short
    # handlers, at least 55 of which short calls must use.
    raw = run.material()
    n, cs, m, ss = t.histogram(raw[8], t.b.EXTRA)
    short = n - cs[250]
    assert short == 55
    remaining = m - ss[250] - short
    assert remaining == 64 and remaining < m - ss[100] == 105
    assert ss[100] - ss[250] == 14 < short
    assert short - (ss[50] - ss[250]) == 10
    # In another scene four fixed differences are only 40 ms.
    n, cs, m, ss = t.histogram(raw[7], t.b.BASE)
    for service, actual in [(80, 14), (40, 188)]:
        pairs = [(260, 220)] * 4 + [(260, 80)] * 14 + [(110, service)] * 174
        assert len(pairs) == n
        assert cs == t.b.above([c * t.rpc.MS for c, _ in pairs], t.b.BASE)
        assert ss == t.b.above(
            [s * t.rpc.MS for _, s in pairs] + [80 * t.rpc.MS] * (m - n), t.b.BASE
        )
        assert sum(c - s > 50 for c, s in pairs) == actual
