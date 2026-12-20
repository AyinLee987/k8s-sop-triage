from dataclasses import replace

import pytest

from scripts import cart_read_provenance as audit


@pytest.mark.parametrize("key", audit.TWINS)
def test_identical_text_but_different_attribution(key):
    left, right = audit.TWINS[key]
    bodies = ["\n".join(audit.lab.line(c)[1] for c in t.second) for t in (left, right)]
    assert bodies[0] == bodies[1]
    assert (left.status >= 500) != (right.status >= 500)
    for t in (left, right):
        assert audit.reference(t) == t.row
        assert audit.score(t, bodies[0])["fixture_reference"] == t.status
        assert audit.lab.compare(t.pair())["row_content"]
        times = [audit.lab.line(c)[0] for c in t.second]
        assert times == sorted(times)
        assert sum(500 <= x <= 1500 for x in times) == (1 if key in ("expanded", "reversed") else 2)
    for method in ("first", "last", "any_5xx"):
        assert sum(audit.score(t, bodies[0])[method] == t.status for t in (left, right)) == 1


def test_sanity_checks_for_reference_labels():
    original = audit.TWINS["expanded"][0]
    for change in ({"row": 2}, {"status": 302}, {"second": "aa"}, {"first": "t"}):
        with pytest.raises(ValueError):
            audit.reference(replace(original, **change))
