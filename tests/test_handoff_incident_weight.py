"""R288. Preserve incident weights, the full denominator and independent review costs."""

import pytest

from scripts import handoff_incident_weight as t

ARMS = ("original", "blind", "repeat", "verify", "legacy")


@pytest.mark.parametrize("proposal", [None, [], [2, 3]])
def test_original_ignores_any_suggested_change(proposal):
    assert t.route("original", proposal, [2, 3]) == ([], False, 0)


@pytest.mark.parametrize("arm", ARMS[1:])
def test_missing_proposal_is_distinct_from_an_explicit_keep(arm):
    assert t.route(arm, None, [2]) == ([], True, 1)
    assert t.route(arm, [], [2]) == ([], False, 1)
    assert t.route(arm, [], None) == ([], False, 1)


def test_blind_spends_one_call_even_if_another_view_would_disagree():
    assert t.route("blind", [3], [2]) == ([3], False, 1)
    assert t.route("blind", [2, 3], None) == ([2, 3], False, 1)


@pytest.mark.parametrize("arm", ["repeat", "verify", "legacy"])
def test_no_partial_edits_after_an_unsuccessful_second_check(arm):
    for peer in (None, [], [2], [3]):
        assert t.route(arm, [2, 3], peer) == ([], True, 2)
    assert t.route(arm, [3], [2]) == ([], True, 2)
    assert t.route(arm, [2, 3], [2, 3]) == ([2, 3], False, 2)


@pytest.mark.parametrize("proposal", [[2], [3]])
def test_exact_repeat_and_guard_support_are_different(proposal):
    assert t.route("repeat", proposal, [2, 3]) == ([], True, 2)
    for arm in ("verify", "legacy"):
        assert t.route(arm, proposal, [2, 3]) == (proposal, False, 2)


@pytest.mark.parametrize("invalid", [[1], [2, 2], [3, 2], [2.0], [True], "2"])
def test_reject_primary_or_malformed_secondary_references(invalid):
    with pytest.raises(ValueError):
        t.route("verify", invalid, [2, 3])
    with pytest.raises(ValueError):
        t.route("verify", [2], invalid)


def test_incidents_get_equal_weight_across_unequal_numbers_of_drafts():
    gain = ("FV01", False, True)
    loss = ("FL08", True, False)
    flat = ("FL08", True, True)
    # One incident improves on all four drafts, the other loses one in three.
    items = [gain] * 4 + [loss, flat, flat]
    assert t.weighted_delta(items) == 33.333
    assert t.weighted_delta([loss, flat, gain, flat]) == 33.333
    assert t.weighted_delta([(k, y, x) for k, x, y in items]) == -33.333
    assert t.weighted_delta([gain] * 10 + [loss]) == 0
    assert t.weighted_delta([gain, ("FL08", False, False)]) == 50


@pytest.mark.parametrize(
    "items",
    [
        [],
        [("", False, True)],
        [(1, False, True)],
        [("FL08", 0, True)],
        [("FL08", False, 1)],
        [("FL08", True, False), ("FV01", None, False)],
        [("FV01", False)],
    ],
)
def test_weights_reject_empty_or_invalid_scores(items):
    with pytest.raises(ValueError):
        t.weighted_delta(items)


def test_two_passing_drafts_need_not_agree_or_have_safe_edits():
    def version(success):
        return {"single": success, "v4": success, "strict": success}

    item = {
        "case": "FV08",
        "source": "legacy",
        "eligible": [2, 3],
        "truth": {"2": True, "3": None},
        "hidden": [[2], [3]],
        "G": [[2], [3]],
        "S": [[], []],
        "versions": {
            "": version(False),
            "2": version(True),
            "3": version(True),
            "2,3": version(False),
        },
    }
    verified = t.paper(item, "verify")
    assert verified["new"]["single"] and verified["mismatch"]
    assert verified["items"] == [1, 0, 1]
    assert t.paired([verified])["known_gain"] == 0
    for rejected in (t.paper(item, "verify", swapped=True), t.paper(item, "repeat")):
        assert rejected["manual"] and not rejected["changed"]
        assert not rejected["new"]["single"]
    item["hidden"] = [[2], [2]]
    accepted = t.paper(item, "repeat")
    assert accepted["items"] == [1, 0, 0]
    assert t.paired([accepted])["known_gain"] == 1


def test_public_archive_preserves_original_legacy_and_blind_denominators():
    arms = t.check()["arms"]
    for k in ARMS:
        assert arms[k]["all"]["n"] == 84
        # FV01 and FV08 together have four legacy Codex drafts, three fresh
        # Codex drafts and six HolmesGPT pilot drafts, including ineligible ones.
        assert arms[k]["outside"]["n"] == 84 - 4 - 3 - 6
        assert arms[k]["outside"]["tasks"] == 16
        assert arms[k]["all"]["tasks"] == 18
        assert arms[k]["eligible"]["n"] == 33
        by_case = arms[k]["by_case"]
        assert by_case.keys() == arms[k]["without"].keys()
        for case, held in arms[k]["without"].items():
            assert held["tasks"] == 17
            for field in ("n", "old", "single", "gain", "loss"):
                assert held[field] + by_case[case][field] == arms[k]["all"][field]
    # R271 reported 36 unedited passes on 51 ineligible drafts. R286 added
    # 5 and 16 on the eligible set. The legacy guard rescued two on both reads.
    assert arms["original"]["all"]["single"] == 36 + 5
    assert arms["blind"]["all"]["single"] == 36 + 16
    assert arms["legacy"]["all"]["single"] == 41 + 2

    assert arms["blind"]["outside"]["with_pending_restored"] == 39
    assert arms["blind"]["outside"]["gain_requires_pending"] == 2
    assert arms["verify"]["all"]["moved_once_or_more"] == [7, 0, 0]


@pytest.mark.parametrize("still_passes", [False, True])
def test_cooccurrence_does_not_imply_dependence(still_passes):
    def grade(ok):
        return dict.fromkeys(("single", "strict", "v4"), ok)

    source = {
        "eligible": [2, 3],
        "case": "FL08",
        "source": "pilot",
        "truth": {"2": True, "3": None},
        "versions": {
            "": grade(False),
            "2": grade(still_passes),
            "2,3": grade(True),
            "3": grade(False),
        },
        "hidden": [[2, 3], [2, 3]],
        "G": [[], []],
    }
    x = t.paired([t.paper(source, "blind")])
    assert x["gain"] == 1 and x["known_gain"] == 0
    assert x["gain_requires_pending"] == int(not still_passes)
    assert x["with_pending_restored"] == int(still_passes)
