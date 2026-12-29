import pytest

from scripts import rpc_handoff_run as run


def test_enrollment_is_immutable(tmp_path):
    path = tmp_path / "test"
    run.enroll(path)
    rows, tokens = run.inputs(path)
    assert len(rows) == 10 and len(tokens) == 30
    with pytest.raises(FileExistsError):
        run.enroll(path)
    tokens["02"][1] = "a" * 16
    (path / "tickets.json").write_text(run.h.encode(tokens), encoding="utf8")
    with pytest.raises(ValueError):
        run.inputs(path)


def test_blinded_prefix_does_not_leak_later_judgments():
    rows = run.material()
    results = {
        "01": {
            "answer": {
                "notes": ["first", "second", "third"],
                "final": "secret",
                "checks": ["private"],
            }
        }
    }
    out = run.prefix(rows, results, "01", 1)
    assert out["registered"] == ["first"] and len(out["screens"]) == 1
    assert all(
        text not in run.h.encode(out)
        for text in ("secret", "private", "second", "third")
    )
    assert run.prefix(rows, results, "01", 2)["registered"] == ["first", "second"]
    with pytest.raises(ValueError):
        run.prefix(rows, results, "01", 4)
    with pytest.raises(ValueError):
        run.prefix(rows, results, "01", True)
