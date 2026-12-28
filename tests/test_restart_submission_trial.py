import pytest

from scripts import restart_submission_trial as s

TARGET = "所有 Pod restartCount 0"
ITEM = {
    "phrase": TARGET,
    "pages": {"摘录_对象及原文": [["检查", TARGET + "，其余待查"]]},
    "notes": [{"issued": 7}],
}
ACTION = {
    "action": "限定范围",
    "quote": TARGET,
    "issued": 7,
    "replacement": "可见值为零",
    "reason": "检查范围",
}


def test_minimal_records_preserve_order_no_resources_or_env():
    original = {
        "containers": [{"name": "app", "env": ["omitted"]}, {"name": "relay"}],
        "statuses": [
            {"name": "relay", "restartCount": 0, "ready": True},
            {"name": "app", "restartCount": 3},
        ],
    }
    assert s.details(original) == {
        "spec": [{"name": "app"}, {"name": "relay"}],
        "status": [
            {"name": "relay", "restartCount": 0, "ready": True},
            {"name": "app", "restartCount": 3},
        ],
    }
    assert s.details({"images": [{"name": "api", "image": "omitted"}]}) == {
        "status": [{"name": "api"}]
    }
    assert s.details(
        {"limits": [{"n": "api", "r": {}}], "restarts": [0], "ready": [False]}
    ) == {"spec": [{"name": "api"}], "restarts": [0], "ready": [False]}


def test_excerpts_keep_object_and_qualifiers():
    assert s.snippets(
        {
            "root_causes": [
                {"object": "a", "evidence": ["并非所有 Pod 无重启", "irrelevant"]}
            ],
            "not_causes": [{"object": "b", "why": TARGET}],
        }
    ) == [["a", "并非所有 Pod 无重启"], ["b", TARGET]]


@pytest.mark.parametrize(
    ("diff", "expected"),
    [
        ({}, "inspect"),
        ({"issued": 2}, "source"),
        ({"quote": "不存在"}, "quote"),
        ({"quote": "所有 Pod"}, "other"),
        ({"replacement": " "}, "malformed"),
        ({"action": "保留"}, "malformed"),
        ({"action": "保留", "replacement": "", "quote": "", "issued": 0}, "keep"),
    ],
)
def test_quote_is_only_a_precondition_for_review(diff, expected):
    assert s.check(ITEM, ACTION | diff) == expected


def test_ambiguous_match_and_off_task():
    other = {"pages": {"摘录_对象及原文": [["a", TARGET], ["b", TARGET]]}}
    assert s.check(ITEM | other, ACTION) == "quote"
    assert s.check(ITEM | {"phrase": None}, ACTION) == "other"
    assert s.check(ITEM, None) == "invalid"


def test_stop_does_not_depend_on_ambiguous_texts():
    data = [{"phrase": (s.CLEAR | s.MIXED).get(i)} for i in range(20)]
    rows = [
        {"i": i, "check": "inspect" if i in s.CLEAR else "keep"}
        for i in range(20)
        for rep in range(2)
    ]
    assert s.first_perfect(data, rows)
    rows[2 * min(s.CLEAR)]["check"] = "keep"
    assert not s.first_perfect(data, rows)


def test_do_not_pool_repeats_or_count_ambiguous_actions_as_net_gains():
    from scripts import restart_submission_eval as ev

    def row(claim, a, b, original, extra):
        return {
            "claim": claim,
            "ordinary1": a,
            "ordinary2": b,
            "original": original,
            "extra": extra,
            "first": 1,
        }

    rows = [
        row("clear", "correct", "correct", 1, 1),
        row("clear", "quote", "correct", 0, 1),
        row("mixed", "correct", "correct", 1, 0),
        row("absent", "other", "keep", 0, 1),
        row("absent", "keep", "keep", 0, 0),
    ]
    counts = ev.tally(rows, "ordinary", "union")
    assert counts["selected"] == 4 and counts["pairs_clear"] == 3
    assert counts["stable_clear"] == 1 and counts["stable_mixed"] == 1
    assert counts["risk_absent"] == counts["edits_absent"] == 1
    assert ev.tally(rows, "ordinary", "first")["selected"] == 5
    assert ev.tally(rows, "ordinary", "original")["risk_absent"] == 0


def test_published_submission_summary_has_all_conditions():
    import csv

    from scripts import restart_submission_eval as ev

    with ev.DEFAULT.open(encoding="utf-8", newline="") as fp:
        rows = list(csv.DictReader(fp))
    ev.validate(rows)
    assert [ev.tally(rows, "notice", g)["selected"] for g in ev.GATES] == [
        20,
        6,
        16,
        8,
        11,
    ]
    with pytest.raises(ValueError):
        ev.validate(rows[:-1])
    rows[1]["notice1"] = "missing"
    with pytest.raises(ValueError):
        ev.validate(rows)
