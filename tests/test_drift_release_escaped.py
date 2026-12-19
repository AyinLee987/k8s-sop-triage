"""Check the two literal escaped periods on one ReplicaSet annotation, in both directions."""

import pytest
from test_drift_revision_fields import _fn, _review

from scripts import release_handoff as handoff

_GOOD = handoff._REV
_BAD = handoff._UNESCAPED


def _check(columns):
    request = {"name": "kubernetes_tabular_query", "arguments": {**handoff._SCOPE, "columns": columns}}
    return handoff._check(request, "revision")


def test_author_requests_match_their_explicit_jobs_after_the_fixed_client_control():
    for jobs, goals in (
        (handoff._sealed(), ("revision", "first_image", "revision")),
        (handoff._later(), ("first_image", "revision")),
    ):
        for job, goal in zip(jobs, goals, strict=True):
            assert handoff._check(job, goal) == "requested"
            assert handoff._check(job, "first_image" if goal == "revision" else "revision") == "missing"


@pytest.mark.parametrize(
    "columns",
    [
        _BAD,
        _GOOD.replace(r"\.", ".", 1),
        _GOOD.replace(r"\.io", ".io"),
        _GOOD.replace("\\", "\\\\"),
        _GOOD.replace("/revision", "/revision-history"),
        _GOOD.replace("annotations", "labels"),
        _GOOD.replace(".metadata", ".spec.template.metadata"),
        _GOOD.replace("REVISION:", "NAME:"),
        _GOOD + ",V:" + _BAD.split("REVISION:")[1],
        _GOOD + ",V:" + _GOOD.split("REVISION:")[1],
    ],
)
def test_nearby_or_ambiguous_variants_cannot_be_treated_as_supported(columns):
    assert _check(columns) == "unknown"


@pytest.mark.parametrize("filter_pattern", ["", "SENSITIVE"])
def test_same_intended_field_but_only_one_direction_eliminates_the_path_error(filter_pattern):
    a, b = (_fn(q, "replicasets", filter_pattern=filter_pattern) for q in (_BAD, _GOOD))
    fixed = _review(a, b)
    broken = _review(b, a)
    assert fixed["before"] == broken["after"] == ["metadata_path"]
    assert fixed["after"] == broken["before"] == []
    for r in (fixed, broken):
        assert r["state"] == "compared" and not r["changes"] and not r["tool_changed"]
        assert r["confirm"] == (["row_filter"] if filter_pattern else [])
