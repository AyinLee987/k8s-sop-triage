"""Match the actual final draft to both grades, including unchanged controls."""

from scripts import symptom_self_grade as s


def test_every_reused_draft_has_both_receipts():
    groups, plans = s.choices()
    table = s.locations()
    n = 0
    for slot, versions in s.g.prior.variants.variants(plans).items():
        for move in versions:
            a, b = [table[slot, tuple(move), rep] for rep in (1, 2)]
            assert a != b
            n += 1
    assert n == 111 and len(table) == 240
    assert {k: len(v) for k, v in groups.items()} == {
        "fresh": 6,
        "legacy": 36,
        "pilot": 18,
        "formal": 24,
    }
    assert plans["N002"]["B1"] == plans["N002"]["S1"] == [2]
    assert plans["N002"]["S2"] == [2, 3]
    assert plans["FV02-r3"]["I1"] == []


def test_pilot_tradeoff_is_not_hidden_by_net_change():
    data = s.summarize()
    for p, rows in data["per_read"].items():
        for row in rows:
            for a, v in row["vs_initial"].items():
                for rec in v.values():
                    assert not rec["missing"]
                    assert rec["now"] - rec["base"] == len(rec["gain"]) - len(
                        rec["loss"]
                    )
                if p == "pilot" and a[0] in ("I", "S"):
                    assert v["success"]["gain"] == ["FV07-r1"]
                    assert v["success"]["loss"] == ["FV02-r3", "FV08-r2"]
