"""Synthetic decision boundaries and a temporary, independently keyed trio of graded runs."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_claim_scope_audit import _grade
from test_query_arguments import _FILTER, _LABEL
from test_query_arguments_history import _control, _history
from test_table_columns import _service
from test_tool_localization_query import _table
from test_trajectory_review import SECRET

from scripts import coach_coverage as audit


def _public(text):
    for token in (
        "FL02",
        "v4-learn-S0",
        "private-",
        SECRET,
        _LABEL,
        _FILTER,
        ".metadata.name",
        "tool_call_id",
        "root_causes",
        "answer_file",
        "by_run",
    ):
        assert token not in text


def _screen(raw):
    before = deepcopy(raw)
    result = audit.screen(raw)
    assert raw == before
    _public(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return result


def test_concurrent_cross_tool_hints_keep_each_preview_and_share_a_decision():
    # The jq correction is already in flight. The generic column issue is manual.
    raw = _history(["jq", _service(), "table", _control("jq"), _table()], ["table", _table()])
    raw["tool_calls"].reverse()
    row = _screen(raw)
    assert row["ready"] is True and row["earlier_than_v1"] is False
    assert (row["hints"], row["previews"], row["decisions"], row["v1_hints"]) == (6, 3, 2, 3)
    assert (row["early_hints"], row["early_previews"]) == (4, 2)


@pytest.mark.parametrize(
    "items,hints,v1",
    [
        (["jq", "table"], 2, 0),
        ([_service()], 1, 1),
        (["table", _service()], 2, 1),
        ([_control("jq")], 0, 0),
    ],
)
def test_an_advice_arriving_at_the_final_answer_is_not_an_earlier_opportunity(items, hints, v1):
    row = _screen(_history(items))
    assert row["ready"] is True and row["earlier_than_v1"] is False
    assert row["hints"] == row["previews"] == hints
    assert row["v1_hints"] == v1
    assert row["decisions"] == int(hints > 0)
    assert row["early_hints"] == row["early_previews"] == 0


@pytest.mark.parametrize("first,second,earlier", [(_table(), "table", True), ("table", _table(), False)])
def test_first_comparison_and_cutoff_follow_reply_visibility_not_dispatch(first, second, earlier):
    raw = _history([first, _control("jq")], [second], [_control("jq")])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(4))
    row = _screen(raw)
    assert row["earlier_than_v1"] is earlier
    assert row["decisions"] == row["hints"] == 2
    assert row["early_hints"] == row["v1_hints"] == 1
    assert row["early_previews"] == int(earlier)


@pytest.mark.parametrize("damage", ["query_params", "original_body", "answer"])
def test_unverified_or_unmatched_references_do_not_silently_delete_visible_advice(damage):
    raw = _history(["jq"], [_service()])
    original = _screen(raw)
    assert original["ready"] is True and original["earlier_than_v1"] is True
    if damage == "query_params":
        raw["tool_calls"][0]["result"]["params"] = {"kind": "private-alternate"}
    elif damage == "original_body":
        raw["tool_calls"][1]["result"]["data"] += " "
    else:
        raw["result"] = raw["messages"][-1]["content"] = "private-malformed"
    row = _screen(raw)
    assert row["ready"] is False
    for key in ("hints", "previews", "decisions", "early_hints", "early_previews", "v1_hints"):
        assert row[key] == original[key]


def test_interrupted_tool_group_cannot_be_counted_as_fully_verified():
    raw = _history(["jq", "table"])
    raw["messages"].insert(4, {"role": "user", "content": "private-interruption"})
    row = _screen(raw)
    assert row["ready"] is False and row["hints"] == 1
    assert row["decisions"] == 1 and row["early_hints"] == 0


@pytest.fixture
def archive(tmp_path, monkeypatch):
    names = ("FL02-r1.json", "FL02-r2.json", "FL02-r3.json")
    monkeypatch.setattr(audit.trajectory_cost, "FILES", names)
    monkeypatch.setattr(audit.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(audit.review_audit, "GRADES", tmp_path)
    records = [
        _history([_control("jq")]),
        _history(["table", "jq"], [_service()]),
        _history([_table(), _table()]),
    ]
    key, grades = {}, []
    # The only failure is repeat 2, while the synthetic blind key lists it first.
    for repeat, suffix in [(2, "A"), (3, "B"), (1, "C")]:
        code = f"FL02-{suffix}"
        name = names[repeat - 1]
        payload = json.dumps(records[repeat - 1], indent=2).encode("utf8") + b"\r\n"
        (tmp_path / name).write_bytes(payload)
        key[code] = {
            "answer_file": f"results/holmes_batch/v4-learn-S0/{name}",
            "answer_sha256": sha256(payload).hexdigest(),
            "tag": "v4-learn-S0",
            "repeat": repeat,
            "cluster": None,
        }
        grade = _grade(["private-extra"] if repeat == 2 else [])
        grades.append(dict(grade, run=code, id=f"v4-learn-S0 FL02 r{repeat}"))
    (tmp_path / "grades_final.json").write_text(json.dumps({"runs": grades}), encoding="utf8")
    (tmp_path / "blind_key.json").write_text(json.dumps(key), encoding="utf8")
    return names


@pytest.mark.parametrize("order", [(0, 1), (1, 0, 2), (0, 1, 1)])
def test_invalid_source_inventory_never_opens_grades(archive, tmp_path, monkeypatch, order):
    paths = [tmp_path / archive[n] for n in order]
    monkeypatch.setattr(audit.trajectory_cost, "sources", lambda _: paths)
    monkeypatch.setattr(audit.compare_grades, "load", lambda _: pytest.fail("premature grade access"))
    with pytest.raises(ValueError):
        audit.collect()


def test_all_sources_are_frozen_in_order_before_reading_or_matching_grades(archive, tmp_path, monkeypatch):
    seen = []
    screen, load, match = audit.screen, audit.compare_grades.load, audit.review_audit.match

    def freeze(raw, **options):
        seen.append(len(raw["tool_calls"]))
        return screen(raw, **options)

    def labels(path):
        assert path == tmp_path / "grades_final.json"
        seen.append("labels")
        return load(path)

    def join(grades, key, files):
        assert tuple(files) == archive
        seen.append("join")
        return match(grades, key, files)

    monkeypatch.setattr(audit, "screen", freeze)
    monkeypatch.setattr(audit.compare_grades, "load", labels)
    monkeypatch.setattr(audit.review_audit, "match", join)
    report = audit.collect()
    assert seen == [1, 3, 2, "labels", "join"]
    assert report["runs"] == report["source_digests_checked"] == 3
    assert report["questions"] == report["failed"] == 1
    assert report["exposure"]["failed"]["early_previews"] == 2
    assert report["signals"]["earlier_than_v1"]["failed"] == 1
    assert report["signals"]["manual_only"]["passed"] == 1
    _public(json.dumps(report, ensure_ascii=False, allow_nan=False))


def test_legacy_answer_without_digest_does_not_count_as_verified(archive, tmp_path):
    key_file = tmp_path / "blind_key.json"
    key = json.loads(key_file.read_bytes())
    del key["FL02-A"]["answer_sha256"]
    key_file.write_text(json.dumps(key), encoding="utf8")
    report = audit.collect()
    assert report["runs"] == 3 and report["source_digests_checked"] == 2


def test_replacing_a_tampered_file_when_grades_open_cannot_change_the_frozen_digest(
    archive, tmp_path, monkeypatch
):
    path = tmp_path / archive[0]
    original = path.read_bytes()
    path.write_bytes(original + b" ")
    load = audit.compare_grades.load

    def restore(grade_file):
        path.write_bytes(original)
        return load(grade_file)

    monkeypatch.setattr(audit.compare_grades, "load", restore)
    with pytest.raises(ValueError):
        audit.collect()
    assert path.read_bytes() == original


def test_cli_publishes_only_aggregate_information_and_never_replaces_an_existing_file(
    archive, tmp_path, capsys
):
    dest = tmp_path / "coverage.json"
    args = ["--out", str(dest)]
    assert audit.main(args) == 0
    saved = dest.read_bytes()
    assert json.loads(saved) == audit.collect()
    captured = capsys.readouterr()
    _public(saved.decode("utf8") + captured.out + captured.err)
    with pytest.raises(SystemExit) as exc:
        audit.main(args)
    assert exc.value.code == 2 and dest.read_bytes() == saved


@pytest.mark.parametrize("damage", ["digest", "missing_key"])
def test_invalid_source_or_missing_grade_join_fails_privately_without_an_artifact(
    archive, tmp_path, capsys, damage
):
    if damage == "digest":
        source = tmp_path / archive[1]
        source.write_bytes(source.read_bytes() + b"\n")
    else:
        (tmp_path / "blind_key.json").write_text("{}", encoding="utf8")
    dest = tmp_path / "invalid.json"
    with pytest.raises(SystemExit) as exc:
        audit.main(["--out", str(dest)])
    assert exc.value.code == 2 and not dest.exists()
    captured = capsys.readouterr()
    assert not captured.out
    _public(captured.err)


def test_cli_does_not_accept_external_grade_or_source_locations(tmp_path, monkeypatch):
    dest = tmp_path / "not-created.json"
    monkeypatch.setattr(audit, "collect", lambda: pytest.fail("must refuse before reading the archive"))
    for option in ("--source", "--grades"):
        with pytest.raises(SystemExit) as exc:
            audit.main(["--out", str(dest), option, str(tmp_path)])
        assert exc.value.code == 2 and not dest.exists()


def test_already_issued_is_not_a_manual_diagnostic_or_an_additional_preview():
    row = _screen(_history(["jq", _control("jq")]))
    assert row["ready"] and row["hints"] == row["decisions"] == 1
    assert row["manual"] == row["previews"] == 0
    manual = _screen(_history([_table()]))
    assert manual["manual"] == manual["hints"] == 1


def test_shared_budgets_are_additive_and_never_expose_individual_decisions(archive, tmp_path):
    dest = tmp_path / "budgets.json"
    assert audit.main(["--matched-budgets", "--out", str(dest)]) == 0
    expected = audit.collect()
    combined = json.loads(dest.read_bytes())
    _public(json.dumps(combined))
    limited = combined.pop("matched_budgets")
    assert combined == expected and "boundaries" not in dest.read_text("utf8")
    assert limited["totals"] == {"pairs": 2, "verified": 2, "longer": 2, "more_requests": 2}
    for result in limited["limits"].values():
        assert sum(result["hint"].values()) == sum(result["multiple_decisions"].values()) == 2
    assert limited["limits"]["all"]["multiple_decisions"]["insufficient"] == 2
    assert limited["limits"]["exact"]["hint"]["no_common"] == 2
    assert limited["limits"]["turns"]["hint"]["insufficient"] == 2
    assert limited["limits"]["all"]["hint"]["failed_only"] == 1
    assert limited["limits"]["all"]["hint"]["both"] == 1
