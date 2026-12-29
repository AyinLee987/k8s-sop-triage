from copy import deepcopy

import pytest

from scripts import incident_retry_coverage as audit
from triage import incident_pages as pages
from triage import incident_reader as reader

P = {"command": "logs svc server"}
BAD = {**P, "key": "memo"}
OTHER = {"command": "logs svc"}


@pytest.fixture
def source():
    return {
        "resources": {
            "pods": [
                {
                    "metadata": {"name": "svc"},
                    "spec": {"containers": [{"name": "server"}]},
                }
            ]
        },
        "logs": {"svc server": "aa\nbb\naa\ncc"},
    }


def calls(source, *arguments):
    records = []
    for ms, args in enumerate(arguments, 1):
        ok, body = reader.reply(source, records, "inspect", args, ms, paged=True)
        r = reader.receipt(records, "inspect", args, ms, ok, body)
        records.append(r)
        yield r, body


@pytest.mark.parametrize(
    ("extra", "status", "count"),
    [
        ([], "none", 0),
        ([{**P, "include": "aa"}], "partial", 2),
        ([OTHER], "other", 4),
        ([{**P, "take": 1}, {**P, "skip": 1}], "other", 4),
        ([P], "same", 4),
    ],
)
def test_cover_by_coordinate(source, extra, status, count):
    pairs = list(calls(source, P, BAD, *extra))
    before = deepcopy(pairs)
    (row,), gaps = audit.compare(source, pairs, [2])
    assert (row["outcome"], row["earlier"], row["later"]) == (status, 4, count)
    assert pairs == before and not gaps


def test_initial_page_is_not_tail(monkeypatch, source):
    monkeypatch.setattr(pages, "LIMIT_BYTES", 70)
    source["logs"]["svc server"] = "\n".join("x" * 24 for _ in range(3))
    (r,), gaps = audit.compare(source, calls(source, BAD, P, P), [1])
    assert r["page_lines"] == 1 and r["tail_missing"] == r["tail"] == 2
    assert r["exact"] == r["first_covered"] == 2
    assert gaps == {"svc server": 2}


def test_other_form_then_exact(source):
    (row,), _ = audit.compare(source, calls(source, BAD, OTHER, P), [1])
    assert row["first_covered"] == 2 and row["exact"] == 3


def test_reject_wrong_substitution_and_bad_history(source):
    pairs = list(calls(source, BAD, P))
    with pytest.raises(ValueError):
        audit.compare(source, pairs, [])
    with pytest.raises(ValueError):
        audit.compare(source, calls(source, {**P, "unknown": 1}), [1])
    pairs[0][0]["size"] += 1
    with pytest.raises(ValueError):
        audit.compare(source, pairs, [1])
