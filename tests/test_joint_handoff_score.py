from copy import deepcopy

import pytest

from scripts import joint_handoff as run
from scripts import joint_handoff_score as s


def mock_ledger():
    lock = run.checked()
    keys = [tuple(x) for x in lock["jobs"].values()]
    eligible = [key for key in keys if key[0] != s.src.PRIMARY or key[1] == "J"]
    data = {"revisions": {}, "labels": [], "grades": {}}
    for j, z in lock["jobs"].items():
        k = tuple(z)
        no = k not in eligible
        data["revisions"][j] = {
            "marks": None if no else {"checks": []},
            "usage": None,
            "issue": "exit" if no else "",
        }
        if not no:
            data["labels"].append(
                {"job": list(k), "roots": [[["cartservice"], "secondary", "cpu"]]}
            )
    g = run.grade({k: "example" for k in eligible})
    data["jobs"] = g.jobs
    data["seal"] = g.seal()
    for j, (name, *_) in g.jobs.items():
        n = 2 if name.startswith("FL08") else 1
        data["grades"][j] = {
            "issue": "",
            "marks": {
                "causes": [["对", "对"]] * n,
                "extra": 0,
                "success": True,
                "strict": True,
            },
            "usage": [10, 4, 2],
        }
    return data


@pytest.fixture(scope="module")
def sample():
    return mock_ledger()


def test_coverage_and_reuse(sample):
    x = s.score(sample)
    assert x["assessment"]["primary"]["J"]["joint"] == [True, True]
    assert x["assessment"]["primary"]["N"]["whole"] == "missing"
    assert x["assessment"]["missing"]
    assert not x["assessment"]["eligible_for_manual_confirmation"]
    assert x["assessment"]["reused"] == ["FV08-r2", "FV08-r3"]
    assert x["assessment"]["controls"] == ["FL08-r2", "FL08-r3", "FV08-r1"]
    assert x["cases"]["FV08-r2"]["J"]["copies"] == x["cases"]["FV08-r2"]["N"]["copies"]
    assert x["usage"]["grades"]["calls"] == 36
    assert x["usage"]["revisions"]["recorded"] == 0


def test_vote_split(sample):
    x = deepcopy(sample)
    j = next(j for j, k in x["jobs"].items() if k == [s.src.PRIMARY, "J", 1, 2])
    x["grades"][j]["marks"].update(extra=1, success=False, strict=False)
    y = s.score(x)
    a = y["cases"][s.src.PRIMARY]["J"]
    assert [v["status"] for v in a["copies"]] == ["split", "yes"]
    assert a["aggregate"]["judge_disagreements"] == 1
    assert y["assessment"]["primary"]["J"]["joint"] == [False, True]


@pytest.mark.parametrize("field", ["jobs", "grades", "revisions", "labels", "seal"])
def test_invalid_links(sample, field):
    data = deepcopy(sample)
    if field == "labels":
        data[field].append(data[field][0])
    elif field == "seal":
        data[field]["model"] = "wrong"
    else:
        data[field].pop("001")
    with pytest.raises(ValueError):
        s.index(data, run.checked())


def test_disclosure_and_evidence():
    assert s.shipping(None) == "unknown"
    assert s.shipping([[[], "primary", "unknown"]]) == "unknown"
    assert (
        s.shipping([[["cartservice", "shippingservice"], "secondary", "config"]])
        == "yes"
    )
    assert s.shipping([[["cartservice"], "secondary", "cpu"]]) == "no"
    v = {
        "status": "yes",
        "causes": [{"credit": "yes"}] * 2,
        "shipping": "no",
        "extra": [0, 0],
    }
    assert s.jointly_correct(v)
    for field, payload in (
        ("extra", [0, None]),
        ("shipping", "unknown"),
        ("causes", [{"credit": "yes"}]),
        ("shipping", "yes"),
    ):
        assert not s.jointly_correct({**v, field: payload})


def test_lost_cause_when_whole_still_failed(sample):
    data = deepcopy(sample)
    for j, (case, arm, _, _) in data["jobs"].items():
        if case != "FL08-r3":
            continue
        mark = data["grades"][j]["marks"]
        mark.update(extra=1, strict=False, success=False)
        if arm == "J":
            mark["causes"] = [["没定", "-"], ["对", "对"]]
    z = s.score(data)["assessment"]
    assert z["harm_or_unknown"]
    assert z["differences"]["N"]["lost_causes"] == [["FL08-r3", 1]]
    assert not z["differences"]["N"]["loss"]


def test_checks():
    result = s.checks(
        {
            "revisions": {
                "a": {
                    "marks": {
                        "checks": [
                            {"quote": "unique", "reason": True, "refs": ["V01"]},
                            {"quote": "empty", "reason": False, "refs": None},
                        ]
                    }
                },
                "b": {"marks": None},
            }
        }
    )
    assert result["drafts"] == 1 and result["items"] == 2
    assert result["missing_reason"] == result["invalid_reference_lists"] == 1
    assert result["citations"] == {"V01": 1}


def test_regression_even_without_stability(sample):
    results = s.organize(run.checked(), sample)
    values = results["FL08-r2"]
    values["N"]["copies"][0]["status"] = "no"
    values["J"]["copies"][1]["status"] = "no"
    values["J"]["copies"][1]["causes"][1]["credit"] = "split"
    warnings = s.per_copy({"FL08-r2": values}, "N")
    assert warnings == [
        {
            "case": "FL08-r2",
            "copy": 2,
            "lost": [2],
            "whole": True,
            "possible_extra": False,
        }
    ]


def test_archived_results():
    results = s.verified()
    decision = results["assessment"]
    assert not decision["eligible_for_manual_confirmation"]
    assert not decision["missing"] and decision["harm_or_unknown"]
    assert results["usage"]["revisions"]["recorded"] == 24
    assert results["usage"]["grades"]["recorded"] == 48
    assert results["checks"]["quote"]["unique"] == 532
    main = decision["primary"]
    assert main["O"]["network"] == ["yes"]
    for key in ("N", "Q", "E", "J"):
        assert main[key]["cpu"] == main[key]["network"] == ["no", "no"]
        assert main[key]["joint"] == [False, False]
    assert main["N"]["shipping"] == ["no", "yes"]
    assert main["J"]["shipping"] == ["no", "no"]
    assert main["J"]["refs"] == [["L01", "L02", "L03", "V01"]] * 2
    assert decision["differences"]["O"]["lost_causes"] == [["FL08-r3", 1]]
    assert decision["copy_warnings"]["N"] == [
        {
            "case": "FV08-r1",
            "copy": 2,
            "lost": [],
            "whole": True,
            "possible_extra": True,
        }
    ]
    for arm in ("J", "E"):
        for copy in results["cases"][s.src.PRIMARY][arm]["copies"]:
            assert copy["causes"][1] == {
                "position": "yes",
                "mechanism": "no",
                "credit": "no",
            }
    data = s.h.get(s.DOC)["data"]
    marks = [
        data["grades"][j]["marks"]["causes"][1]
        for j, (name, arm, _, _) in data["jobs"].items()
        if name == s.src.PRIMARY and arm == "J"
    ]
    assert marks == [["对", "如实未定"]] * 4
