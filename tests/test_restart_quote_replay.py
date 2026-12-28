from dataclasses import replace

import pytest

from scripts import restart_quote_replay as replay
from triage import quote_preview as qp

Q = "restartCount 0"
TARGET = "全部 Pod " + Q
DOC = {"a": [{"value": "购物车 " + Q}, {"value": TARGET + "，其余未核"}]}
BOTH = [["A", DOC["a"][0]["value"]], ["B", DOC["a"][1]["value"]]]


def test_two_candidates_do_not_authorize_a_choice():
    v, ok, hit, gated = replay.locate(DOC, BOTH, Q, None)
    assert ok and not hit and not gated
    assert len(v.candidates) == 2
    assert [m.before for m in v.candidates] == ["购物车 ", "全部 Pod "]
    assert replay.assess(DOC, v, ok, hit, TARGET) == ("multiple", True, True)
    assert qp.recheck(DOC, v, path="/a/1/value") == v.candidates[1]
    assert qp.recheck(DOC, v, path="/a/0/Value") is None


def test_unique_literal_may_be_outside_target_or_negated():
    v, ok, hit, gated = replay.locate(DOC, BOTH, "购物车 " + Q, "/a/1/value")
    assert ok and hit and not gated
    assert replay.assess(DOC, v, ok, hit, TARGET) == ("other", False, False)
    assert qp.preview({"x": "并非" + TARGET}, Q).candidates[0].before == "并非全部 Pod "
    # Recheck tests position only. It makes no claim about a negated assertion.
    assert not qp.preview(DOC, "restartCount 1").candidates


def test_redaction_or_omission_blocks_binding():
    for rows in ([BOTH[0], ["B", "[x] " + Q]], BOTH[:1]):
        _, ok, hit, gated = replay.locate(DOC, rows, Q, "/a/0/value")
        assert not (ok or hit or gated)
    masked = {"a": [{"value": "服务甲 " + Q}, {"value": "服务乙 " + Q}]}
    assert not replay.locate(masked, [["", "服务 " + Q]] * 2, Q, None)[1]


def test_identical_occurrences_cannot_be_disambiguated_by_path_alone():
    doc = {"a": "aaaa"}
    view = qp.preview(doc, "aaa")
    assert [c.start for c in view.candidates] == [0, 1]
    assert qp.recheck(doc, view, path="/a") is None


def test_version_context_offsets_escaping_and_change_detection():
    doc = {"a/b~c": ["😀" + Q], "owner": "x"}
    v = qp.preview(doc, Q)
    (hit,) = v.candidates
    assert (hit.start, hit.end, hit.path) == (1, len(Q) + 1, "/a~1b~0c/0")
    assert qp.recheck(doc, v) == hit
    assert qp.recheck(doc | {"owner": "y"}, v) is None
    assert qp.recheck(doc, replace(v, candidates=(replace(hit, start=0),))) is None
    assert (
        qp.recheck(doc, replace(v, candidates=(replace(hit, old_field="stale"),)))
        is None
    )
    a, b = {"owner": "a", "s": Q}, {"owner": "b", "s": Q}
    assert (
        qp.recheck({"a": [b, a]}, qp.preview({"a": [a, b]}, Q), path="/a/0/s") is None
    )


@pytest.mark.parametrize(
    "doc,quote",
    [
        ([], "q"),
        ({"a": True}, " "),
        ({2: "x"}, "x"),
        ({"a": float("inf")}, "x"),
        ({"a": ()}, "x"),
    ],
)
def test_input_validation(doc, quote):
    with pytest.raises(ValueError):
        qp.preview(doc, quote)


def test_replay_has_one_colliding_run():
    import csv

    with replay.DEFAULT.open(encoding="utf8", newline="") as fp:
        rows = list(csv.DictReader(fp))
    stats = replay.totals(rows)
    assert (stats["qualified"], stats["oracle_qualified"]) == (14, 16)
    assert (stats["faithful"], stats["multiple"], stats["aligned"]) == (29, 4, 20)
    assert len({r["run"] for r in rows if r["alignment"] == "multiple"}) == 1
    with pytest.raises(ValueError):
        replay.totals(rows[1:])
