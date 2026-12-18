"""Only annotated anonymous answers can earn V4 credit. No historical answers are loaded."""

import json
from copy import deepcopy
from itertools import product
from random import getstate

import pytest

from scripts import compare_grades, grading_rule_controls
from triage import grading
from triage import redecision_grades as blind


def _answer(name):
    return {
        "root_causes": [
            {
                "object": "boutique/Pod/example",
                "cause": name,
                "role": "secondary",
                "mechanism": "config",
                "confidence": "low",
                "explains": "一部分",
                "evidence": ["GET /cart/checkout"],
                "alternatives": [
                    {
                        "mechanism": "network",
                        "why_not_ruled_out": "缺失",
                        "would_separate": "核对网络",
                    }
                ],
            }
        ],
        "not_causes": [{"object": "boutique/Pod/other", "why": "正常"}],
        "unexplained": [],
        "explanation": "样例",
    }


def _pair(sid="FL04", repeat=1, left="甲", right="乙"):
    return {
        "sid": sid,
        "repeat": repeat,
        "prefix": grading.digest([sid, repeat]),
        "plain": _answer(left),
        "coached": _answer(right),
    }


def _grades(sheet):
    rows = []
    for code in reversed(sheet["answers"]):
        q = sheet["questions"][grading.question(code)]
        labels = [
            {"cause": c["cause"], "location": "对", "mechanism": "对", "fate": "找到"}
            for c in reversed(q["causes"])
        ]
        rows.append({"run": code, "causes": labels, "extra": []})
    return {"packet_id": sheet["packet_id"], "runs": rows}


def _row(grades, code):
    return next(row for row in grades["runs"] if row["run"] == code)


@pytest.fixture(scope="module")
def original():
    sheet, key = blind.prepare([_pair()], seed=681237)
    return sheet, key, _grades(sheet)


@pytest.fixture
def packet(original):
    return deepcopy(original)


def test_permutation_is_private_order_independent_and_local():
    pairs = [_pair("FL04", 2), _pair("FL02"), _pair("FL04", 1, "丙", "丁")]
    before, state = deepcopy(pairs), getstate()
    sheet, key = blind.prepare(pairs, seed=681237)
    assert blind.prepare(pairs[::-1], seed=681237) == (sheet, key)
    assert getstate() == state and pairs == before
    assert len(sheet["questions"]) == 2 and len(sheet["answers"]) == 6
    raw = json.dumps(sheet, ensure_ascii=False)
    for marker in (
        "FL04",
        "FL02",
        '"plain"',
        '"coached"',
        "repeat",
        "seed",
        "grades_final",
        "prefix",
        "results/",
    ):
        assert marker not in raw
    assert all(row["prefix"] not in raw for row in pairs)
    for link in key["pairs"].values():
        row = next(p for p in pairs if p["prefix"] == link["prefix"])
        for arm in ("plain", "coached"):
            assert sheet["answers"][link[arm]] == row[arm]
            assert sheet["answers"][link[arm]] is not row[arm]
    assert set(sheet["rules"]) == {"per_cause", "per_run"}
    assert "按这条原因写的内容判" in sheet["rules"]["per_cause"]["机制"]["对"]
    assert blind.prepare(pairs, seed=2)[1]["pairs"] != key["pairs"]
    assert blind.prepare(pairs, seed=2)[0]["packet_id"] != sheet["packet_id"]


def test_same_report_once_per_question_judgment_restored_per_arm():
    answers = [
        _pair(sid, r, "甲", "甲") for sid in sorted(blind._IDS) for r in range(1, 4)
    ]
    sheet, key = blind.prepare(answers, seed=3)
    assert len(sheet["answers"]) == 8
    grades = _grades(sheet)
    report = blind.score(sheet, key, grades)
    assert report["runs_per_arm"] == 24 and len(report["pairs"]) == 24
    assert report["events"]["pass"]["both"] == 24
    assert not any(row["changed"] for row in report["pairs"])
    assert report["arms"]["plain"] == report["arms"]["coached"]
    assert report["arms"]["plain"]["causes"] == 27
    assert report["arms"]["plain"]["all_pass_questions"] == 8
    assert len({p["pair"] for p in report["pairs"]}) == 24
    assert report == blind.score(
        *json.loads(json.dumps([sheet, key, grades], sort_keys=True))
    )


def test_reversal_and_recurring_question_accounting_use_complete_pairs():
    pairs = [_pair("FL02"), _pair("FL02", 2, "乙", "甲"), _pair("FL03"), _pair("FL04")]
    sheet, key = blind.prepare(pairs, seed=6)
    grades = _grades(sheet)
    for code, answer in sheet["answers"].items():
        if answer["root_causes"][0]["cause"] == "甲":
            row = _row(grades, code)
            row["causes"][0].update(location="错", mechanism="-", fate="漏掉")
    before = deepcopy((sheet, key, grades))
    report = blind.score(sheet, key, grades)
    assert before == (sheet, key, grades)
    assert report["runs_per_arm"] == 4 and report["distinct_answers"] == 6
    event = report["events"]["pass"]
    assert event["left_only"] == 1 and event["right_only"] == 3 and event["net"] == 2
    assert event["questions_up"] == 2 and event["questions_tied"] == 1
    assert report["arms"]["coached"]["all_pass_questions"] == 2
    assert report["arms"]["plain"]["all_pass_questions"] == 0
    assert sorted(p["plain"]["verdict"] for p in report["pairs"]) == sorted(
        ["错", "通过", "错", "部分"]
    )
    assert len({p["question"] for p in report["pairs"]}) == 3
    for marker in (
        "FL0",
        "repeat",
        "prefix",
        "example",
        "丁",
        "甲",
        "乙",
        "seed",
        pairs[0]["prefix"],
    ):
        assert marker not in json.dumps(report, ensure_ascii=False)


def test_decidability_from_standard_and_content_credit_match_original_validator(packet):
    sheet, key, grades = packet
    flags = {c["cause"]: c["decidable"] for c in sheet["questions"]["Q1"]["causes"]}
    assert flags == {"Q1#1": True, "Q1#2": False}
    link = key["pairs"]["P1"]
    # Both answers say "config" in their typed mechanism. The judge supplies content labels.
    for arm, required in (("plain", True), ("coached", False)):
        label = next(
            c
            for c in _row(grades, link[arm])["causes"]
            if flags[c["cause"]] == required
        )
        label.update(mechanism="如实未定", fate="机制没定" if required else "找到")
    result = blind.score(sheet, key, grades)
    assert result["events"]["pass"]["right_only"] == 1
    assert result["events"]["strict_pass"]["neither"] == 1
    assert result["arms"]["plain"]["accepted_unknown"] == 0
    assert result["arms"]["coached"]["accepted_unknown"] == 1
    for arm in ("plain", "coached"):
        row = _row(grades, link[arm])
        fields = result["pairs"][0][arm]
        compare_grades._labels(
            {**fields, **row, "json_ok": True},
            {
                "tag": "synthetic",
                "repeat": 1,
                "cluster": None,
                "cause_decidable": flags,
            },
        )


def test_every_scoring_combination_matches_the_existing_independent_oracle():
    checked = 0
    for size in (1, 2):
        for flags in product((False, True), repeat=size):
            for row, link, result in grading_rule_controls._cases(flags):
                refs = [
                    {"cause": name, "decidable": flag}
                    for name, flag in link["cause_decidable"].items()
                ]
                sheet = {
                    "packet_id": "test",
                    "answers": {row["run"]: {}},
                    "questions": {grading.question(row["run"]): {"causes": refs}},
                }
                labels = {k: row[k] for k in ("run", "causes", "extra")}
                grades = {"packet_id": "test", "runs": [labels]}
                marked = blind._judgments(sheet, grades)[row["run"]]
                assert (
                    marked["verdict"],
                    marked["pass"],
                    marked["strict_pass"],
                ) == result
                checked += 1
    assert checked == 684


def test_extras_never_receive_credit_or_export_free_text(packet):
    sheet, key, grades = packet
    _row(grades, key["pairs"]["P1"]["coached"])["extra"] = [
        {"kind": "被拖累的上游", "object": "private"},
        {"kind": "后台服务", "object": "secret"},
    ]
    result = blind.score(sheet, key, grades)
    assert result["events"]["all_locations"]["both"] == 1
    assert result["events"]["extra"]["right_only"] == 1
    assert result["events"]["pass"]["left_only"] == 1
    assert result["events"]["strict_pass"]["left_only"] == 1
    assert result["arms"]["coached"]["extra_runs"] == 1
    assert result["arms"]["coached"]["extra_count"] == 2
    assert not any(value in json.dumps(result) for value in ("private", "secret"))


@pytest.mark.parametrize(
    "patch",
    [
        {"sid": "FL01"},
        {"sid": "FL08"},
        {"sid": "FT01"},
        {"sid": "FV01"},
        {"sid": "FL02-r2"},
        {"sid": []},
        {"repeat": True},
        {"repeat": 4},
        {"repeat": 0},
        {"repeat": "2"},
        {"prefix": "A" * 64},
        {"prefix": "f" * 63},
        {"prefix": "x" * 64},
        {"tag": "leak"},
        {"plain": None},
        {"coached": {"root_causes": "bad"}},
        {"plain": {"root_causes": [None]}},
        {"coached": {"root_causes": [], "answer_file": "private"}},
        {"coached": {"root_causes": [{"object": "a"}]}},
        {
            "plain": {
                "root_causes": [{"object": "a", "cause": "ok", "evidence": [False]}]
            }
        },
        {
            "plain": {
                "root_causes": [],
                "not_causes": [{"object": "a", "path": "private"}],
            }
        },
    ],
)
def test_malformed_or_out_of_pool_stops_before_loading_references(patch):
    with pytest.raises(ValueError):
        blind.prepare([{**_pair(), **patch}], seed=2)


@pytest.mark.parametrize(
    "text",
    [
        "plain",
        "COACHED",
        "prefix",
        "历史成绩",
        "实验组",
        "对照组",
        "根据提示",
        "FL04-r2",
        "ＦＬ０４",
        "X:\\private",
        "results/grading/a",
        "2025-11-25",
        "a" * 64,
        "12:30:52",
    ],
)
def test_private_markers_in_nested_free_text_are_rejected(text):
    pair = _pair()
    pair["coached"]["root_causes"][0]["alternatives"][0]["would_separate"] = text
    with pytest.raises(ValueError):
        blind.prepare([pair], seed=1)


def test_no_missing_slots_or_duplicate_observations():
    first = _pair()
    for pairs in (
        [],
        [first, _pair()],
        [first, {**first, "repeat": 2}],
        [first, {**first, "prefix": "a" * 64}],
    ):
        with pytest.raises(ValueError):
            blind.prepare(pairs, seed=1)
    with pytest.raises(ValueError):
        blind.prepare([first], seed=True)


@pytest.mark.parametrize(
    "bad",
    [
        "sheet",
        "receipt",
        "private",
        "identity",
        "aliases",
        "reference",
        "answer",
        "missing",
        "duplicate",
        "other",
        "partial",
        "wrong_question",
        "fate",
        "signal",
        "extra",
        "overclaim",
        "derived",
        "flag",
    ],
)
def test_incomplete_or_tampered_grading_is_never_compared(packet, bad):
    sheet, key, grades = packet
    row = grades["runs"][0]
    label = row["causes"][0]
    link = key["pairs"]["P1"]
    if bad == "sheet":
        sheet["packet_id"] = "a" * 64
    if bad == "receipt":
        grades["packet_id"] = "b" * 64
    if bad == "private":
        key["seed"] += 1
    if bad == "identity":
        link["prefix"] = "c" * 64
    if bad == "aliases":
        link["plain"], link["coached"] = link["coached"], link["plain"]
    if bad == "reference":
        sheet["questions"]["Q1"]["causes"][0]["decidable"] = False
    if bad == "answer":
        sheet["answers"][row["run"]]["explanation"] = "different"
    if bad == "missing":
        grades["runs"].pop()
    if bad == "duplicate":
        grades["runs"][1] = row
    if bad == "other":
        row["run"] = "Q2-B"
    if bad == "partial":
        row["causes"].pop()
    if bad == "wrong_question":
        label["cause"] = "Q2#1"
    if bad == "fate":
        label["fate"] = "漏掉"
    if bad == "signal":
        label["location"] = "错"
    if bad == "extra":
        row["extra"] = [{"object": "bad", "kind": "unlisted"}]
    if bad == "overclaim":
        grades["pass"] = True
    if bad == "derived":
        row["strict_pass"] = True
    if bad == "flag":
        label["decidable"] = False
    with pytest.raises(ValueError):
        blind.score(sheet, key, grades)


def test_new_fate_conflicts_cannot_be_hidden_by_pass_or_extra_counts():
    # Separate categories that the shared historical reader accepted. An
    # ambiguous location is neither an omission nor an unrelated attribution.
    checked = old = accepted = 0
    for flag, location, mechanism, fate in product(
        (False, True),
        ("对", "没定", "错"),
        ("对", "如实未定", "没定", "错", "-"),
        grading.FATES,
    ):
        if (location == "错") != (mechanism == "-"):
            continue
        checked += 1
        row = {"location": location, "mechanism": mechanism, "fate": fate}
        if location == "错":
            allowed = {"漏掉", "判给别处"}
        elif location == "没定":
            allowed = {"位置没定"}
        elif mechanism == "对":
            allowed = {"找到"}
        elif mechanism == "如实未定":
            allowed = {"找到", "机制没定"}
        else:
            allowed = {"机制没定"}
        try:
            grading.cause_fate(row)
        except ValueError:
            pass
        else:
            old += 1
        for extra in ([], [{"kind": "后台服务", "object": "irrelevant"}]):
            ref = {"cause": "Q1#1", "decidable": flag}
            sheet = {
                "packet_id": "check",
                "answers": {"Q1-A": {}},
                "questions": {"Q1": {"causes": [ref]}},
            }
            response = {
                "packet_id": "check",
                "runs": [
                    {
                        "run": "Q1-A",
                        "extra": extra,
                        "causes": [{"cause": ref["cause"], **row}],
                    }
                ],
            }
            if fate not in allowed:
                with pytest.raises(ValueError):
                    blind._judgments(sheet, response)
                continue
            result = blind._judgments(sheet, response)["Q1-A"]
            strict = location == mechanism == "对"
            conditional = location == "对" and mechanism == "如实未定" and not flag
            assert result["pass"] == (not extra and (strict or conditional))
            assert result["strict_pass"] == (not extra and strict)
            assert result["accepted_unknown"] == int(conditional)
            accepted += not extra
    assert (checked, old, accepted) == (90, 50, 22)


def test_a_single_conflict_rejects_the_complete_packet(packet):
    sheet, key, grades = packet
    row = grades["runs"][-1]
    row["causes"][0].update(location="没定", mechanism="对", fate="漏掉")
    before = deepcopy(grades)
    with pytest.raises(ValueError):
        blind.score(sheet, key, grades)
    assert grades == before
    row["causes"][0]["fate"] = "位置没定"
    assert blind.score(sheet, key, grades)["events"]["pass"]["neither"] == 0
