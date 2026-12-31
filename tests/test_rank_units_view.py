import json

from scripts import rank_units_view as v


def test_offline_view_names_counts_and_reference():
    text = v.render()
    assert v.DOC.read_text(encoding="utf8") == text
    cards = json.loads(text.split('id="data">')[1].split("</script>")[0])
    assert len(cards) == 90 and "<script src" not in text
    data = v.result.h.get(v.DOC.with_name("RANK_UNITS_CROSSCHECK.json"))
    assert (
        data["matched_ranks"] == len(cards) * 3 * 20
        and data["matched_boards"] == len(cards) * 3
    )
    target = cards["q082"]
    for i, arm in enumerate(("down", "base", "up")):
        correct = sum(
            r["target"] == r["ranks"]["raw"][i][0][0].split("_")[0].replace("-db", "")
            for r in cards.values()
        )
        assert data["hits"][arm] == correct
        assert target["ranks"]["both"][i] == target["ranks"]["raw"][1]
