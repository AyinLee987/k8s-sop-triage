import pytest

from scripts import ping_menu_partial as trial


def test_prefix_only():
    d = trial.verified()
    summary = d["summary"]
    assert (summary["complete"], summary["planned"], summary["not_run"]) == (3, 16, 13)
    table = summary["table"]
    assert [e["correct"] for e in table] == [True, False, True]
    assert all(e["fixed"] == e["target"] and not e["errors"] for e in table)
    assert [e["shown_ms"] for e in table[1:]] == [285, 285]
    assert [e["selected"] for e in table[1:]] == ["via", "direct"]


def test_prefix_never_substitutes():
    d = trial.verified()
    lock = trial.menu.verified()
    with pytest.raises(ValueError):
        trial.summarize(d["rows"][::-1], lock)
    with pytest.raises(ValueError):
        trial.summarize(d["rows"][:2], lock)
