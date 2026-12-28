import json

import pytest

from scripts import route_contrast as audit
from triage.request_sample import Completion


def sample(path="/", ms=10, method="GET", status=200, session="abc"):
    return Completion(session, method, path, status, ms, 2)


@pytest.mark.parametrize(
    ("c", "kind"),
    [
        (sample("/_healthz"), "health"),
        (sample(session="x-liveness-probe"), "health"),
        (sample("/cart", method="POST", status=302), "add302"),
        (sample("/cart", status=302), "status"),
        (sample("/setCurrency", method="POST", status=302), "set302"),
        (sample("/setCurrency", status=302), "other"),
        (sample("/cart/checkout", method="POST", status=500), "status"),
        (sample("/cart/checkout", method="POST"), "four"),
        (sample("/cart", method="POST"), "other200"),
        (sample("/product/ABCDEFGHI0"), "four"),
    ],
)
def test_buckets(c, kind):
    assert audit.kind(c) == kind


def test_revoke_only_when_conflict_visible_and_batch_changes_together():
    a, b = sample(), sample(ms=180)
    observations = [(3, [("a", a), ("b", b)]), (7, [("a", None)])]
    assert audit.prefixes(observations) == {"H": [3, False]}
    assert audit.prefixes([(7, observations[0][1]), observations[1]]) == {}
    assert audit.prefixes([*observations, (9, [("a", a), ("b", b)])]) == {
        "H": [3, False]
    }
    assert audit.prefixes([*observations, (9, [("c", a), ("b", b)])]) == {
        "H": [3, True]
    }


def test_no_cross_page_or_cross_product_controls():
    a = sample("/product/ABCDEFGHI0")
    b = a._replace(ms=180)
    c = b._replace(path="/product/ABCDEFGHI1")
    assert not audit.prefixes([(3, [("a", a)]), (3, [("b", b)])])
    assert not audit.prefixes([(3, [("a", a), ("c", c)])])
    assert audit.prefixes([(3, [("a", a), ("b", b)])]) == {"P": [3, True]}


def test_public_projection():
    rows = json.loads(audit.LEDGER.read_text(encoding="utf-8"))
    stats = audit.summarize(rows)
    assert stats["pages"] == 34 and stats["loss_pages"]["display"] == 24
    assert (
        stats["both"]["original"]
        == stats["both"]["allow_status"]
        == stats["both"]["allow_route"]
        == ["FL07-r3", "FL10-r3"]
    )
    assert (
        stats["both"]["user"]
        == stats["both"]["visible"]
        == ["FL04-r2", "FL04-r3", "FL07-r3", "FL09-r1", "FL10-r3"]
    )
    assert stats["within_page"] == {
        "FL07-r3": {"H": [5, True], "P": [5, True]},
        "FL10-r3": {"O": [7, True]},
    }
    assert sum(sum(audit.margins(r)["original"]) for r in rows) == 304
    assert sum(sum(audit.margins(r)["visible"]) for r in rows) == 465


@pytest.mark.parametrize("part", ["display", "turn", "cohort", "sample"])
def test_reject_modified_record(part):
    rows = json.loads(audit.LEDGER.read_text(encoding="utf-8"))
    if part == "display":
        rows[1]["pages"][0][-1] += 1
    if part == "turn":
        rows[1]["pages"][0][2] = rows[1]["pages"][0][3]
    if part == "cohort":
        rows.pop()
    if part == "sample":
        rows[1]["groups"]["four"][0] += 1
    with pytest.raises(ValueError):
        audit.summarize(rows)
