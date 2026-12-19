"""Validate public draft provenance before executing any fixed jq control."""

import json
from types import SimpleNamespace

import pytest

from scripts import drift_metadata_authors as authors


def _fixtures():
    return json.loads(authors._FIXTURE.read_text(encoding="utf8"))


@pytest.mark.parametrize("bad", ["expression", "order", "edit", "namespace", "duplicate"])
def test_only_frozen_controls_are_eligible(bad):
    raw = _fixtures()
    if bad == "expression":
        raw["proposals"]["B"]["params"]["jq_expr"] = ".items"
    elif bad == "order":
        raw["authors"][0]["tasks"] = "ABCD"
    elif bad == "namespace":
        raw["proposals"]["D"]["params"]["namespace"] = "other"
    elif bad == "duplicate":
        raw["authors"].append(raw["authors"][0])
    else:
        raw["authors"][2]["review"] = [{"request": 4}]
    with pytest.raises(ValueError):
        authors.verify(raw, lambda *_: pytest.fail("unverified expression"))


@pytest.mark.parametrize("wrong", [None, "missing", "prefix", "identity", "status"])
def test_all_objects_include_one_null_and_one_distractor(wrong):
    def run(expression, data):
        items = json.loads(data)["items"]
        assert [obj["metadata"]["name"] for obj in items] == ["complete", "missing", "decoy"]
        target = "17" if "annotations" in expression else "web"
        rows = [
            {"name": "complete", "value": target},
            {"name": "missing", "value": None},
            {"name": "decoy", "value": target},
        ]
        if wrong == "missing":
            rows.pop(1)
        if wrong == "prefix":
            rows[-1]["value"] = "other"
        if wrong == "identity":
            rows[0]["name"] = "another"
        return SimpleNamespace(
            returncode=int(wrong == "status"),
            stderr=b"",
            stdout=b"\n".join(json.dumps(x).encode() for x in rows),
        )

    if wrong:
        with pytest.raises(ValueError):
            authors.verify(_fixtures(), run)
    else:
        report = authors.verify(_fixtures(), run)
        assert report == {"drafts": 12, "authors": 3, "unique": 4, "edits": 0, "jq_rows_verified": 6}
