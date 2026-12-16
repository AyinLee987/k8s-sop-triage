"""Fixed EndpointSlice controls. Unit tests use no executable or recorded query."""

import json
from types import SimpleNamespace

import pytest

from scripts import endpoint_nested_controls as nested


def _cases(reverse=False):
    return {
        name: (params, data, expected) for name, params, data, expected in nested.iter_cases(reverse=reverse)
    }


def _result(rows, error=None):
    output = "".join(json.dumps(r) + "\n" for r in rows)
    diagnostic = error.removeprefix("jq expression failed: ") + "\n" if error else ""
    return SimpleNamespace(returncode=5 if error else 0, stdout=output.encode(), stderr=diagnostic.encode())


def _fake_run(code, payload):
    assert code in (nested._FIRST, nested._BEFORE, nested._AFTER)
    if code == nested._FIRST:
        return _result([], nested._INDEX)
    data = nested._projection(json.loads(payload)["items"], before=code == nested._BEFORE)
    return _result(data["results"], data["stderr"])


@pytest.mark.parametrize("reverse", [False, True])
def test_same_totals_cannot_identify_the_ready_port(reverse):
    rows = _cases(reverse)
    p1, a, expected = rows["aligned"]
    p2, b, moved = rows["swapped"]
    assert p1 == p2 and a != b
    assert [r["p"] for r in a["results"]] == [r["p"] for r in b["results"]]
    assert [r["members"][0]["a"] for r in a["results"]] == [r["members"][0]["a"] for r in b["results"]]
    assert expected["ready_true"] == moved["ready_true"] == 1
    assert expected["target_ready"] == 1 and expected["target_other"] == 0
    assert moved == dict(expected, target_ready=0, target_other=1)
    for params, data, answer in rows.values():
        counts = nested.endpoint_evidence.summarize(params, data, target=("http", "TCP", 8080))
        assert counts == answer
        if counts is not None:
            assert all(type(n) is int and n >= 0 for n in counts.values())
            assert (
                counts["target_ready"] + counts["target_other"] + counts["target_unresolved"]
                == counts["ready_addressed"]
            )


def test_counts_are_per_member_and_not_products_of_unrelated_arrays():
    counts = {k: v[2] for k, v in _cases().items()}
    assert counts["multiple_addresses"]["address_entries"] == 3
    assert counts["multiple_addresses"]["target_ready"] == 1
    assert counts["split_members"]["ready_true"] == 1
    assert counts["split_members"]["ready_addressed"] == 0
    assert counts["split_tuple"]["joint_ready"] == 1 and counts["split_tuple"]["target_other"] == 1
    for name in ("missing_ports", "empty_ports", "missing_protocol", "missing_name", "missing_port"):
        assert counts[name]["target_unresolved"] == 1
    for name in ("numeric_ready", "text_ready", "missing_ready"):
        assert counts[name]["ready_true"] == 0 and counts[name]["ready_false"] == 1
    assert counts["empty_members"]["member_rows"] == 1
    assert counts["empty_addresses"]["addressed_members"] == 1
    assert not any(counts["empty_list"].values())


def test_partial_jq_stream_is_not_a_smaller_success():
    for reverse in (False, True):
        _, data, expected = _cases(reverse)["missing_addresses"]
        assert data["matches_found"] == int(reverse) and data["stderr"] == nested._ITERATE
        assert expected is None and nested._verify(data, expected) == {"verified": 0}
        with pytest.raises(ValueError):
            nested._decode(_result(data["results"]), data)


@pytest.mark.parametrize("defect", ["alias", "order", "identity", "ready_type", "port"])
def test_independent_oracle_checks_more_than_row_counts(defect):
    _, data, _ = _cases()["aligned"]
    first, second = rows = json.loads(json.dumps(data["results"]))
    if defect == "alias":
        first["members"][0]["other"] = first["members"][0].pop("a")
    elif defect == "order":
        rows.reverse()
    elif defect == "identity":
        first["members"], second["members"] = second["members"], first["members"]
    elif defect == "ready_type":
        first["members"][0]["ready"] = 1
    else:
        first["p"][0]["port"] = 9090
    with pytest.raises(ValueError):
        nested._decode(_result(rows), data)


def test_unexpected_planner_text_is_never_run(monkeypatch):
    executed = []

    def run(code, data):
        executed.append(code)
        return _fake_run(code, data)

    bad = SimpleNamespace(call=2, status="offer", expression="not a fixture")
    monkeypatch.setattr(nested.endpoint_dispatch, "plan", lambda *_: (bad,))
    with pytest.raises(ValueError):
        nested.experiment(run)
    assert executed == [nested._FIRST]


def test_all_pairs_use_identical_inputs_and_only_numeric_exports():
    seen = []

    def run(code, data):
        seen.append((code, data))
        return _fake_run(code, data)

    report = nested.experiment(run)
    assert report["orders"] == 2 and report["cases"] == 18
    assert report["counts"] == {
        "pairs": 36,
        "before_errors": 34,
        "after_errors": 2,
        "after_nonempty": 33,
        "after_partial_rejected": 1,
        "after_verified_nonempty": 32,
        "after_joint_ready": 14,
        "after_target_ready": 4,
    }
    assert len(seen) == 73 and seen[0][0] == nested._FIRST
    for left, right in zip(seen[1::2], seen[2::2], strict=True):
        assert (left[0], right[0]) == (nested._BEFORE, nested._AFTER)
        assert left[1] == right[1]

    def numeric(value):
        return all(numeric(n) for n in value.values()) if isinstance(value, dict) else type(value) is int

    assert numeric(report)
    for text in ("192.0.2.", "http", "8080", ".items", "jq_expr", "Cannot", "TCP", "synthetic"):
        assert text not in json.dumps(report)


def test_numeric_mismatch_is_fatal(monkeypatch):
    _, data, counts = _cases()["aligned"]
    monkeypatch.setattr(nested.endpoint_evidence, "summarize", lambda *a, **k: dict(counts, target_ready=True))
    with pytest.raises(ValueError):
        nested._verify(data, counts)


def test_no_output_on_bad_executable_and_no_overwrite(tmp_path, capsys):
    path = tmp_path / "control.json"
    args = ["--jq", str(tmp_path / "private-missing"), "--out", str(path)]
    with pytest.raises(SystemExit):
        nested.main(args)
    assert not path.exists() and "private" not in capsys.readouterr().err
    path.write_text("keep")
    with pytest.raises(SystemExit):
        nested.main(args)
    assert path.read_text() == "keep"
