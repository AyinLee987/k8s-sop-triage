from collections import Counter

import pytest

from scripts import commitment_result as r


def test_phase_summary_reproduces_archive():
    result = r.verified()
    rows = r.t.verified()
    keys = r.references()
    assert set(result["entries"]) == set(rows)
    for name, prefix in (("q", "q"), ("u", "u"), ("ob", "qu"), ("t", "t")):
        block = result["groups"][name]
        sample = {k: v for k, v in rows.items() if v["case"][0] in prefix}
        changed = {
            k
            for k, v in sample.items()
            if v["prior"] == "hold" and v["first"] != v["service"]
        }
        bad = {k for k, v in sample.items() if v["service"] != keys[v["case"]]}
        assert len(sample) == block["send"] and len(bad) == block["wrong"]
        for name2, flag in (("BL", "L"), ("BD", "D")):
            selected = {k for k in changed if sample[k][flag]}
            got = block["methods"][name2]
            assert len(selected & bad) == got["caught"]
            assert len(selected - bad) == got["blocked"]
            for group, pool in (("expected", set(sample)), ("expected_B", changed)):
                sizes = Counter(sample[k]["arm"] for k in pool)
                slots = Counter(sample[k]["arm"] for k in selected)
                exp = sum(
                    slots[sample[k]["arm"]] / sizes[sample[k]["arm"]]
                    for k in bad & pool
                    if sample[k]["prior"] == "hold"
                )
                assert exp == pytest.approx(got[group]["new_wrong"])


def test_detection_positions_and_harm():
    result = r.verified()
    outside = result["groups"]["ob"]
    assert outside["wrong"] == outside["new_wrong"] == 10
    assert outside["methods"]["hold"]["hold_right_to_wrong"] == 0
    assert outside["methods"]["BL"]["recovered"] == 9
    assert not result["advance"]
    dev = result["groups"]["t"]["methods"]["BL"]
    assert dev["caught_cases"] == ["t002"]
    assert dev["recovered_cases"] == ["t010"]
