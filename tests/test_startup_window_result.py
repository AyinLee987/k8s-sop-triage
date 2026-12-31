from scripts import startup_window_result as r


def test_recompute_unambiguous_startups_from_counts():
    source = r.t.verified()
    d = r.verified()
    assert set(d["labels"]) == source.keys()
    for group, report in d["groups"].items():
        section = {k: x for k, x in source.items() if k.startswith(group)}
        for arm, j in r.t.RULES.items():
            block = report["methods"][arm]
            selected = {}
            for k, item in section.items():
                names = [name for name, row in item["windows"].items() if row[j][1]]
                if len(names) == 1:
                    n, a, _ = item["windows"][names[0]][j - 1]
                    if not a and (n > 0 or arm == "loose"):
                        selected[k] = names[0]
            assert block["coverage"] == len(selected)
            assert block["hits"] == sorted(
                k for k, v in selected.items() if d["labels"][k] == v
            )
            assert sum(block["reasons"].values()) == block["n"] == len(section)


def test_effect_on_scores_and_selections_bounded():
    cases = r.verified()["groups"]["u"]["changes"]
    for change in cases.values():
        for mode in ("drop", "random"):
            edit = change[mode]
            assert not edit["score"] or change["bounds_score"] or edit["lost"]
            assert not edit["pick"] or change["bounds_pick"] or edit["lost"]


def test_rendered_archive():
    text = r.t.DOC.with_suffix(".html").read_text(encoding="utf8")
    assert text == r.render() and "__DATA__" not in text
    assert all(
        w not in text
        for w in (
            "inject_time",
            "root_cause_service",
            "logs.parquet",
            "re3ob_",
            "re2ob_",
        )
    )
