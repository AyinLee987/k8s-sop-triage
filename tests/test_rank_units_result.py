from scripts import rank_units_result as r


def test_separate_top_service_metric_and_agreement():
    original = {"q": [{"name": "a_one", "score": 1}, {"name": "a_two", "score": 1}]}
    sample = {"q": {"service": "a", "first": {"service": "b", "dispatch": "send"}}}
    reverse = r.summary(sample, original, {"q": original["q"][::-1]})
    assert reverse["top_metric"] == reverse["tied"] == ["q"]
    assert (
        reverse["hits"] == 1 and not reverse["top_service"] and not reverse["members"]
    )
    changed = r.summary(sample, original, {"q": [{"name": "b_one", "score": 2}]})
    assert changed["loss"] == changed["send_changed"] == changed["members"] == ["q"]
    assert changed["hits"] == 0 and changed["send_agree"] == 1


def test_gate_requires_advantage_over_dropping_undefined_columns():
    base = {
        "raw": {"hits": 2},
        "std": {"hits": 4, "loss": ["a"], "fixed_services": ["x", "y"]},
        "drop": {"hits": 4, "loss": ["b"]},
    }
    scopes = {"std": {"down": {"order": [], "top_service": []}}}
    assert not r.check(base, scopes)["advance"]
    base["std"]["loss"] = []
    assert r.check(base, scopes)["advance"]
    scopes["std"]["down"]["order"] = ["b"]
    assert not r.check(base, scopes)["advance"]


def test_archived_changes_and_held_labels():
    obj = r.verified()
    for method, rows in obj["changes"].items():
        for effect in rows.values():
            assert effect["hits"] == obj["base"][method]["hits"] + len(
                effect["gain"]
            ) - len(effect["loss"])
            assert (
                set(effect["top_service"])
                <= set(effect["top_metric"])
                <= set(effect["order"])
            )
