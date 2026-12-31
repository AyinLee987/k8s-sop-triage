"""Cross-check R420 gates with direct ratios, sorting and sample counts."""

from fractions import Fraction

from scripts import query_joint_result as result


def test_against_fraction_and_order_statistics():
    raw = result.j.verified()
    report = result.verified()
    assert len(report["cases"]) == len(raw["cases"]) == 13
    for k, (before, after) in raw["cases"].items():
        a, b = before["traces"], after["traces"]
        sh = after["shuffle"]
        threshold = sorted(sh["both"], reverse=True)[9]
        assert report["cases"][k]["p95"] == threshold
        for arm in ("both", "outer"):
            hits = b[arm][0]
            qualifies = hits >= 3 and Fraction(hits, b["n"]) > Fraction(
                a[arm][1], a["n"]
            )
            if arm == "both":
                qualifies = (
                    qualifies and hits > threshold and 2 * sh["changed"] >= b["n"]
                )
            assert qualifies == (k in report["eligible"][arm])
    assert report["advance"] == {k: len(v) >= 3 for k, v in report["eligible"].items()}
