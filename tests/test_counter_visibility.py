"""R345 counter coverage with synthetic pages only."""

import json
from copy import deepcopy

import pytest

from scripts.counter_visibility import evaluate


def row(service="cart", n=4, d=80, clean=True, a=False, b=False, c=True):
    return [service, n, d, clean, a, b, c]


def page(issued, turn, *rows):
    return {"issued": issued, "turn": turn, "window": 300, "rows": list(rows)}


def report(*pages, cut=8):
    return {"cut": cut, "pages": list(pages)}


def test_target_states_include_absent_target_and_invalid_denominators():
    records = {
        "F1-r1": report(),
        "F2-r1": report(page(2, 4, row(n=None), row(d=0), row(d=None))),
        "F2-r2": report(page(2, 5, row("other"))),
        "F3-r1": report(page(1, 5, row(n=0, a=True))),
        "F4-r1": report(page(2, 6, row(clean=False, c=False))),
        "F5-r1": report(page(3, 7, row())),
        "F6-r1": report(page(8, 8, row(a=True))),
    }
    targets = dict.fromkeys(records, "cart")
    initial = {k: [] for k in records}
    saved = deepcopy(records)
    result = evaluate(records, targets, initial)
    assert records == saved and json.loads(json.dumps(result)) == result
    assert result["early"]["states"] == {
        "no_request": 1,
        "no_reading": 2,
        "no_positive": 1,
        "redacted": 1,
        "clipped": 1,
        "visible": 1,
    }
    assert result["early"]["target"]["positive"] == 3
    assert result["early"]["target"]["clean"] == 2
    assert result["early"]["target"]["A"]["visible"] == 1
    assert result["recovered"] == ["F5-r1"] and not result["advance"]


def test_different_windows_do_not_cancel_local_losses_or_fill_the_early_cut():
    records = {
        "F1-r1": report(
            page(20, 4, row(), row()),
            page(21, 5, row(a=True, b=True, c=False)),
            cut=4,
        )
    }
    result = evaluate(records, {"F1-r1": "cart"}, {"F1-r1": ["db"]})
    info = result["details"]["F1-r1"]
    assert info["early"]["state"] == "clipped"
    assert info["full"]["state"] == "visible"
    assert info["full"]["positive"] == [20, 21]
    assert info["full"]["C"] == [20] and info["full"]["A"] == [21]
    assert result["early"]["target"]["C"]["gain"] == 1
    full = result["full"]["target"]
    assert full["A"]["page_clipped"] == 1
    assert full["C"]["page_gain"] == full["C"]["page_loss"] == 1
    assert full["C"]["gain"] == full["C"]["loss"] == 0
    assert full["B"]["page_visible"] == 1


def test_other_includes_all_services_in_reports_without_cpu_fault():
    records = {
        "F1-r1": report(page(1, 9, row("mail"), row("cart"))),
        "F2-r1": report(page(1, 4, row("mail"), row("db")), page(2, 5, row("db"))),
    }
    result = evaluate(
        records, {"F1-r1": "cart", "F2-r1": None}, {k: [] for k in records}
    )
    assert result["early"]["states"]["no_request"] == 1
    assert result["early"]["other"]["C"]["gain"] == 2
    assert result["full"]["other"]["C"]["gain"] == 3
    assert result["full"]["other"]["C"]["page_gain"] == 4
    assert result["full"]["target"]["n"] == 1
    assert not result["recovered"]


def test_gate_requires_distinct_early_omissions_and_valid_registration():
    records = {
        k: report(page(1, 6, row())) for k in ("F1-r1", "F1-r2", "F2-r1", "F3-r1")
    }
    targets = dict.fromkeys(records, "cart")
    initial = {"F1-r1": [], "F1-r2": ["db"], "F2-r1": ["cart"], "F3-r1": None}
    result = evaluate(records, targets, initial)
    assert result["recovered_questions"] == ["F1"] and not result["advance"]
    assert result["early"]["omitted"]["C"]["gain"] == 2
    assert result["early"]["selected"]["C"]["gain"] == 1
    assert result["early"]["invalid"]["C"]["gain"] == 1
    initial["F2-r1"] = []
    assert evaluate(records, targets, initial)["advance"]


@pytest.mark.parametrize("early_loss", [False, True])
def test_loss_at_either_cut_blocks_advancement(early_loss):
    records = {k: report(page(2, 5, row())) for k in ("F1-r1", "F2-r1")}
    records["F3-r1"] = (
        report(page(3, 8, row(a=True, c=False)), page(4, 9, row()))
        if early_loss
        else report(page(3, 9, row(a=True, c=False)))
    )
    result = evaluate(records, dict.fromkeys(records, "cart"), {k: [] for k in records})
    assert len(result["recovered_questions"]) == 2 and not result["advance"]
    assert result["early"]["target"]["C"]["loss"] == int(early_loss)
    assert result["full"]["target"]["C"]["loss"] == int(not early_loss)


def test_missing_report_cannot_silently_change_denominator():
    with pytest.raises(ValueError):
        evaluate({"F1-r1": report()}, {"F1-r1": None}, {})
