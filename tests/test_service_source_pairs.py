"""Verify the scope of the v1.36.1 output and independently check the one-read upper bound."""

import json
from itertools import product

from service_source_pairs import _DATA, _NAMES, _read, audit, cases

from triage import decision_drift


def test_printed_names_and_complete_truth_for_every_case():
    assert _DATA["client"] == "v1.36.1"
    assert sorted(tuple(s["selectors"]) for s in _DATA["cases"]) == sorted(product(_NAMES, repeat=2))
    for case in _DATA["cases"]:
        full = case["both"]["stdout"].splitlines()[1:]
        assert not case["both"]["stderr"]
        assert [r.split()[0] for r in full] == list(_NAMES)
        assert [r.split()[-1] for r in full] == case["selectors"]
        for i, name in enumerate(_NAMES):
            assert _read(case, name, "selector") == case["selectors"][i]
            assert _read(case, name, "label") == name
            assert case["pages"][name]["original"]["stderr"].startswith("error: invalid array index")
            paths = case["pages"][name]
            assert (paths["selector"] == paths["label"]) == (name == case["selectors"][i])
    changed = _DATA["changed_labels"]
    assert [r.split()[-1] for r in changed["selector"]["stdout"].splitlines()[1:]] == list(_NAMES)
    assert [r.split()[-1] for r in changed["label"]["stdout"].splitlines()[1:]] == list(reversed(_NAMES))


def test_paired_blind_groups_and_sufficiency():
    stats = audit()
    assert stats["one"] == stats["two"] == 8 and stats["stop"] == 16
    assert stats["first"] == stats["last"] == 4
    assert stats["blind_groups"] == 2 and stats["indistinguishable"] == 4
    assert stats["expected"] == 32


def test_both_original_positions_remain_known_even_when_the_retry_works():
    for h, _, missing, _ in cases():
        first = decision_drift.first_verified(decision_drift.locate(h, compacted=False))
        assert [(e["issued"], e["turn"], e["verified_by"]) for e in first] == [
            (1, 1, "draft"),
            (2, 1, "draft"),
        ]
        retry = [json.loads(q["function"]["arguments"]) for q in h[5]["tool_calls"]]
        assert [i for i, r in enumerate(retry) if ".metadata.labels.app" in r["columns"]] == missing
