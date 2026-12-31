from copy import deepcopy

import pytest

from scripts import receipt_result as stop
from scripts import receipt_view as view


def test_unsubmitted_bounded_by_exit_without_fabricating_submission(tmp_path):
    a = stop.a
    for name in ("transport", "observed"):
        (tmp_path / name).mkdir()
    text = "data"
    sha = a.gate.sha(text)
    a.gate.once(
        tmp_path / "01.json", {"n": 1, "at": 1, "op": "pods", "digest": sha, "bytes": 4}
    )
    a.gate.once(
        tmp_path / "observed" / "01.json",
        {"args": {"command": "pods"}, "sha": sha, "data": text},
    )
    a.gate.once(
        tmp_path / "transport" / "01.json",
        {
            "began": 1100000000,
            "encoded": 1200000000,
            "command": ["pods"],
            "error": False,
            "sha": sha,
        },
    )
    stream, counts = a.unsubmitted(tmp_path, 1, 2)
    assert len(stream) == counts["calls"] == 1
    with pytest.raises(ValueError):
        a.unsubmitted(tmp_path, 1, 1.15)
    assert not (tmp_path / "end").exists() and not (tmp_path / "receipt").exists()


def test_no_failed_comparison_disguised_as_a_grade():
    data = stop.verified()
    assert data["not_started"] == ["FV07"]
    assert not data["graded"]
    rows = data["cases"]["FV03"]["arms"]
    for name in ("B", "C"):
        row = rows[name]
        assert not row["submitted"]
        assert row["queries"]["calls"] == row["checkpoint"]["trigger"] == 2
        assert not row["checkpoint"]["registered"]
        assert data["signals"][name]["record_arrivals"] == 0
    assert rows["B"]["checkpoint"]["rejected_queries"] == 1
    assert rows["C"]["checkpoint"]["rejected_queries"] == 0
    assert "success" not in view.combine(data)["FV03"]["A"]
    assert view.render() == view.PAGE.read_text(encoding="utf8")


@pytest.mark.parametrize("field", ["warning", "approval_messages", "record_arrivals"])
def test_permission_outcome_requires_observation(field):
    data = deepcopy(stop.verified())
    data["signals"]["B"][field] = 1 if field == "record_arrivals" else False
    with pytest.raises(ValueError):
        stop.verify(data)
