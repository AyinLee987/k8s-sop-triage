"""Prove the presentations differ only for the newly visible conflicts."""

import json
from collections import Counter, defaultdict

import service_mixed_reader as lab


def test_no_change_to_disjoint_first_investigations_or_repeated_service_cases():
    old, keys = lab.original.build()
    lab.rubric._check(old, keys)
    books, keys = lab.build()
    assert lab.manifest(books, keys) == lab._MANIFEST
    pairs = defaultdict(dict)
    for book, rows in keys.items():
        assert len({k["case"] for k in rows.values()}) == 36
        assert Counter(k["arm"] for k in rows.values()) == {"first": 18, "revised": 18}
        for line in books[book].splitlines()[-36:]:
            page = json.loads(line)
            record = rows[page.pop("id")]
            assert "mixed_ready_ports" not in line and "state" not in line
            pairs[record["case"]][record["arm"]] = page, record
    changed = 0
    for views in pairs.values():
        left, old = views["first"]
        right, new = views["revised"]
        assert old["full"] == new["full"]
        if new["full"] != "X":
            assert left == right and old["key"] == new["key"]
            continue
        assert old["key"] == ["U", []] and new["key"][0] == "X"
        changed += 1
        (info,) = [row["slices"] for row in right["calls"] if "ready_ports" in row.get("slices", {})]
        ports = info["ready_ports"]
        assert ports["matched"] == ports["different"] == 1 and ports["members"] == 2 + ports["unresolved"]
        info["ready_ports"] = None
        assert right == left
    assert changed == 12


def test_fully_supported_conflict_requires_both_counts_and_the_right_citation():
    _, keys = lab.build()
    perfect = {book: {code: item["key"] for code, item in rows.items()} for book, rows in keys.items()}
    report = lab.collect(perfect)
    before, after = [report["totals"][k] for k in lab._VIEWS]
    assert before["exact"] == after["exact"] == 36
    assert (before["full_supported"], after["full_supported"]) == (24, 36)
    assert before["supported_decisions"] == after["supported_decisions"] == 12
    assert (before["conflicts"], after["conflicts"]) == (0, 12)
    assert (before["uncertain"], after["uncertain"]) == (18, 6)
