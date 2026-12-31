from scripts import release_checks as q


def test_added_real_service_can_still_lose_exactness():
    result = q.merge(
        ["frontend"],
        ["cartservice", "other"],
        {"frontend": "cpu", "cartservice": "network"},
    )
    assert result["new_true"] == ["cartservice"] and result["new_extra"] == ["other"]
    assert not result["after_exact"]


def test_preserve_extra_already_present_and_missing_reads():
    result = q.merge(["x", "y"], ["y"], {"x": "cpu"})
    assert not result["new_extra"] and not result["after_exact"]
    assert q.merge(None, ["x"], {"x": "cpu"}) == {"missing": True}


def test_doubles_need_both_repeats_and_no_added_error_anywhere():
    truth = {k: {"f": "cpu", "p": "network"} for k in "ab"}
    truth["c"] = {"q": "app"}
    picks = {"a": [["p"], ["p"]], "b": [["p"], ["p"]], "c": [["q"], ["q"]]}
    budget = {
        "cases": {
            "a": {"services": ["f"]},
            "b": {"services": ["f"]},
            "c": {"services": []},
        },
        "better": True,
    }
    assert q.comparison(picks, truth, budget)["pass"]
    budget["cases"]["c"]["services"] = ["f"]
    result = q.comparison(picks, truth, budget)
    assert (
        not result["pass"] and result["loss"] == ["c"] and len(result["new_extra"]) == 2
    )
    budget["cases"]["c"]["services"] = []
    picks["b"][0] = ["f", "p"]
    assert q.comparison(picks, truth, budget)["dual_gains"] == ["a"]


def test_verified_rollout_counts_and_unions():
    report = q.verified()
    all_rows = report["result"]["all"]
    assert report["summary"]["sources"]["raw"] == 509
    assert report["summary"]["sources"]["intact"] == 0
    assert report["summary"]["sources"]["changed"] == 0
    assert all_rows["budget"]["cpu"] == 4 and all_rows["budget"]["other"] == 6
    assert all_rows["budget"]["latest"]["cpu"] == 0
    assert all_rows["C"]["gain"] == ["FL08"] and all_rows["C"]["loss"] == [
        "FL02",
        "FL06",
    ]
    assert not report["advance"]
    assert report["result"]["unique"]["budget"]["selected"] == 4
