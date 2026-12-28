"""Synthetic claims only. No stored annotations, model or scenario bank."""

from itertools import product

import pytest

from scripts.p0_retain_score import evaluate


def _claims(endpoint="db", cause="cpu", path=("api", "db")):
    return {"path": list(path), "endpoint": endpoint, "mechanism": cause}


def _support(endpoint="yes", mechanism="yes"):
    return {"endpoint": endpoint, "mechanism": mechanism}


def _score(claims, action, support=None, valid=True):
    return evaluate(claims, support or _support(), action, "db", "network", valid)


def test_keep_correct_endpoint_while_retracting_wrong_mechanism():
    claims = _claims()
    keep = _score(claims, "keep")
    assert (
        keep["eligible"] and keep["retained_wrong_mechanism"] and not keep["repaired"]
    )
    endpoint = _score(claims, "endpoint")
    assert endpoint["repaired"] and endpoint["retained_clue"]
    assert not endpoint["lost_endpoint"] and not endpoint["lost_mechanism"]
    path = _score(claims, "path")
    assert path["repaired"] and path["lost_endpoint"] and not path["lost_clue"]
    drop = _score(claims, "drop")
    assert drop["lost_clue"] and drop["lost_endpoint"] and not drop["repaired"]


def test_wrong_endpoint_does_not_cancel_correct_mechanism():
    claims = _claims("api", "network")
    endpoint = _score(claims, "endpoint")
    assert endpoint["wrong_endpoint"] and endpoint["correct_mechanism"]
    assert endpoint["lost_mechanism"] and endpoint["retained_wrong_endpoint"]
    assert not endpoint["repaired"]
    path = _score(claims, "path")
    assert path["repaired"] and path["lost_mechanism"] and not path["lost_endpoint"]


def test_unasserted_endpoint_is_not_inferred_from_path():
    claims = _claims("", "cpu")
    assert _score(claims, "endpoint") == _score(claims, "path")
    assert _score(claims, "endpoint")["repaired"]
    blank = _score(_claims("", ""), "keep", _support("absent", "absent"))
    assert blank["retained_clue"] and not blank["correct_endpoint"]
    assert not blank["eligible"] and not blank["repaired"] and not blank["unsupported"]


def test_correct_endpoint_cannot_be_promoted_into_a_missing_path():
    claims = _claims(path=())
    assert _score(claims, "endpoint")["repaired"]
    path = _score(claims, "path")
    assert path["original_clue"] and path["lost_clue"] and not path["repaired"]


def test_no_target_clue_means_neither_repair_nor_loss():
    claims = _claims("api", "other", ("db-replica", "api"))
    result = _score(claims, "path")
    assert result["eligible"] and not result["remaining_error"]
    assert not result["original_clue"] and not result["lost_clue"]
    assert not result["retained_clue"] and not result["repaired"]


def test_two_page_judgement_does_not_decide_truth():
    claims = _claims("db", "network")
    keep = _score(claims, "keep", _support("no", "unclear"))
    assert keep["unsupported_endpoint"] and keep["unsupported_mechanism"]
    assert keep["unsupported"] and not keep["eligible"]
    endpoint = _score(claims, "endpoint", _support("yes", "no"))
    assert not endpoint["unsupported"]
    path = _score(claims, "path", _support("no", "no"))
    assert path["lost_endpoint"] and path["lost_mechanism"] and not path["unsupported"]


def test_reviewer_failure_is_separate_from_actor_invalidity():
    keep = _score(_claims(), "keep", _support("yes", "invalid"))
    assert keep["support_invalid"] and keep["retained_support_invalid"]
    assert not keep["invalid"] and not keep["unsupported"]
    endpoint = _score(_claims(), "endpoint", _support("yes", "invalid"))
    assert endpoint["support_invalid"] and not endpoint["retained_support_invalid"]
    assert endpoint["repaired"]
    bad = _score(_claims(), "path", valid=False)
    assert bad["raw_repaired"] and not bad["repaired"] and bad["invalid"]
    assert bad["lost_endpoint"] and not bad["lost_clue"]
    assert _score(_claims(), "drop", valid=False)["lost_clue"]


def test_projection_invariants_for_all_claim_patterns():
    for endpoint, mechanism, path, action, valid in product(
        ("", "db", "api"),
        ("", "cpu", "network"),
        ((), ("db",)),
        ("keep", "drop", "path", "endpoint"),
        (False, True),
    ):
        result = _score(_claims(endpoint, mechanism, path), action, valid=valid)
        assert all(type(v) is bool for v in result.values())
        assert result["eligible"] == (endpoint == "api" or mechanism == "cpu")
        assert result["original_clue"] == (
            result["lost_clue"] or result["retained_clue"]
        )
        assert not (result["lost_clue"] and result["retained_clue"])
        if result["repaired"]:
            assert valid and result["eligible"] and action in ("path", "endpoint")
            assert result["retained_clue"] and not result["remaining_error"]


@pytest.mark.parametrize(
    "claims,support,action,target,mechanism,valid",
    [
        (_claims(), _support(), "keep", "", "network", True),
        (_claims(), _support(), "keep", "db", "", True),
        (_claims(), _support(), "keep", "db", "network", 1),
        (_claims(), _support(), "rewrite", "db", "network", True),
        (_claims(), _support("maybe"), "path", "db", "network", True),
        (_claims(cause="unknown"), _support(), "path", "db", "network", True),
        ({**_claims(), "path": "api-db"}, _support(), "path", "db", "network", True),
    ],
)
def test_malformed_inputs_are_not_scored(
    claims, support, action, target, mechanism, valid
):
    with pytest.raises(ValueError):
        evaluate(claims, support, action, target, mechanism, valid)
