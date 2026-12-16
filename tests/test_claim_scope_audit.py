"""Source-only claim alignment and frozen-label sensitivity. Synthetic histories only."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_trajectory_review import SECRET, sidecar_record, two_empty

from scripts import claim_scope_audit as audit


def _grade(extra, *, mechanism="对", good=True):
    return {
        "causes": [{"cause": "FL02#1", "location": "对", "mechanism": mechanism, "fate": "找到"}],
        "pass": not extra,
        "json_ok": good,
        "strict_pass": not extra and mechanism == "对",
        "verdict": "部分" if extra else "通过",
        "extra": [{"object": v, "kind": "无害改动", "basis": SECRET} for v in extra],
        "extra_count": len(extra),
    }


@pytest.mark.parametrize(
    "obj,expected",
    [
        ("cartservice", "literal"),
        ("boutique/Deployment/cartservice (private)", "qualified"),
        ("boutique/Deployment+Pod/cartservice（one）", "qualified"),
        ("boutique/Pod/cartservice-abcdefgh-12345", "queried_pod"),
        ("boutique/Pod/cartservice-abcdefgh-12346", "unresolved"),
        ("cartservice-backup", "unresolved"),
        ("other/Deployment/cartservice", "unresolved"),
        ("cartservice (frontend)", "unresolved"),
        ("cartservice, frontend", "unresolved"),
        ("cartservice (test) then something else", "unresolved"),
        ("cartservice ()", "unresolved"),
        ("wrong prefix cartservice", "unresolved"),
    ],
)
def test_explicit_subject_in_the_right_namespace(obj, expected):
    assert audit._resolution(obj, {"cartservice-abcdefgh-12345"}) == expected


def test_unmatched_does_not_mean_the_claim_is_correct():
    original = sidecar_record()
    raw = deepcopy(original)
    frozen = audit.screen(raw)
    target = frozen["roots"][1]
    assert target["services"] == ["cartservice"] and target["findings"] == ["pod_container_scope"]
    assert target["role"] == "secondary" and not target["draft"] and frozen["root_actions"] == 1
    assert raw == original
    for other in (
        [],
        ["cartservice/other"],
        ["shippingservice"],
        ["cartservice", "cartservice"],
        ["cartservice", "frontend, cartservice"],
    ):
        changed = audit._paired(frozen, _grade(other), {})
        assert not changed["roots"][1]["same_service"]
    assert audit._paired(frozen, _grade(["cartservice"]), {})["roots"][1]["same_service"]
    assert "same_service" not in target
    duplicate = deepcopy(frozen)
    duplicate["roots"][0].update(services=["cartservice", "paymentservice"], resolution="unresolved")
    assert audit._paired(duplicate, _grade(["cartservice"]), {})["unlinked_extras"] == 1
    assert not audit.screen(two_empty())["roots"]


@pytest.mark.parametrize("flag,bounds", [(None, [False, True]), (True, [False, False]), (False, [True, True])])
def test_extra_only_sensitivity_does_not_silently_require_parseable_json(flag, bounds):
    frozen = {"roots": [], "state": "abstain"}
    link = {} if flag is None else {"cause_decidable": {"FL02#1": flag}}
    grade = _grade(["cartservice"], mechanism="如实未定", good=False)
    unchanged = deepcopy(grade)
    result = audit._paired(frozen, grade, link)
    assert grade == unchanged and result["unlinked_extras"] == 1
    assert result["without_extras"] == bounds
    assert not result["original_pass"] and not result["grader_json_ok"]
    assert SECRET not in json.dumps(result)


def test_a_different_error_remains_even_if_all_extras_are_forgiven():
    frozen = audit.screen(sidecar_record())
    for loc, mech, blocker in (("没定", "对", "location"), ("对", "错", "mechanism")):
        grade = _grade(["cartservice"], mechanism=mech)
        grade["causes"][0].update(location=loc, fate="位置没定" if loc == "没定" else "机制没定")
        row = audit._paired(frozen, grade, {})
        assert row["without_extras"] == [False, False] and row["other_limits"] == {blocker: 1}


def _batch(tmp_path, monkeypatch):
    grades = []
    key = {}
    files = ("FL02-r1.json", "FL02-r2.json")
    for rep, suffix in [(2, "A"), (1, "B")]:
        name = files[rep - 1]
        payload = json.dumps(sidecar_record() if rep == 2 else two_empty()).encode()
        (tmp_path / name).write_bytes(payload)
        code = "FL02-" + suffix
        grades.append(
            dict(_grade(["cartservice"] if rep == 2 else []), run=code, id=f"v4-learn-S0 FL02 r{rep}")
        )
        key[code] = {
            "answer_file": f"results/holmes_batch/v4-learn-S0/{name}",
            "tag": "v4-learn-S0",
            "answer_sha256": sha256(payload).hexdigest(),
            "repeat": rep,
            "cluster": None,
        }
    (tmp_path / "grades_final.json").write_text(json.dumps({"runs": grades}), encoding="utf8")
    (tmp_path / "blind_key.json").write_text(json.dumps(key), encoding="utf8")
    monkeypatch.setattr(audit.trajectory_cost, "FILES", files)
    monkeypatch.setattr(audit.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(audit.review_audit, "GRADES", tmp_path)
    return files


def test_labels_only_open_after_all_selections_and_join_by_identity(tmp_path, monkeypatch):
    files = _batch(tmp_path, monkeypatch)
    events = []
    screen, load = audit.screen, audit.compare_grades.load

    def freeze(raw):
        events.append("screen")
        return screen(raw)

    def labels(path):
        events.append("labels")
        return load(path)

    monkeypatch.setattr(audit, "screen", freeze)
    monkeypatch.setattr(audit.compare_grades, "load", labels)
    result = audit.collect()
    assert events == ["screen", "screen", "labels"]
    assert result["questions"] == 1 and result["runs"] == result["source_digests_checked"] == 2
    assert result["views"]["finding"]["items_same_service"] == 1
    assert result["views"]["finding"]["original_pass_runs"] == 0
    assert result["views"]["all_roots"]["items"] == 3
    assert result["views"]["all_secondary"]["items"] == 1
    assert result["views"]["draft"]["items"] == 0
    assert result["by_run"]["FL02-r2"]["extras"] == 1
    assert not any(x in json.dumps(result) for x in ("FL02-A", "FL02-B", "v4-learn-S0", SECRET, "synthetic-"))
    # Even whitespace-only tampering must fail a registered file digest.
    source = tmp_path / files[0]
    source.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        audit.collect()


def test_cli_does_not_overwrite_or_accept_unmatched_input(tmp_path, monkeypatch, capsys):
    _batch(tmp_path, monkeypatch)
    dest = tmp_path / "report.json"
    assert audit.main(["--out", str(dest)]) == 0
    assert not json.loads(capsys.readouterr().out)["unlinked_extras"]
    saved = dest.read_bytes()
    with pytest.raises(SystemExit):
        audit.main(["--out", str(dest)])
    assert dest.read_bytes() == saved
    (tmp_path / "blind_key.json").write_text("{}", encoding="utf8")
    failed = tmp_path / "new.json"
    with pytest.raises(SystemExit):
        audit.main(["--out", str(failed)])
    assert not failed.exists()
