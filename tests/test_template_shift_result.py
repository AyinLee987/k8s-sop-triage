from scripts import template_shift_result as r


def test_unreachable_services_are_kept_as_misses():
    d = r.verified()
    source = r.t.verified()
    all_scores = d["results"]["all"]
    assert all_scores["n"] == 30
    missing = [
        k for k, v in source["tables"].items() if not min(v[d["labels"][k]]["counts"])
    ]
    assert len(missing) == 18
    assert all(source["picks"][k]["drain"] != d["labels"][k] for k in missing)
    for policy in r.t.METHODS:
        selected = [k for k, row in source["picks"].items() if row[policy]]
        assert all_scores["methods"][policy]["covered"] == len(selected)
        assert all_scores["methods"][policy]["hit"] == sum(
            d["labels"][k] == source["picks"][k][policy] for k in selected
        )


def test_dispatch_change_is_measured_once_per_mode_and_ticket():
    d = r.verified()
    s = d["results"]
    source = r.t.verified()
    broken = set()
    for m in ("T", "M"):
        losses = set()
        for k, mode in d["dispatch"].items():
            target = d["labels"][k]
            choice = source["picks"][k]["drain"]
            if mode[m] == target and choice not in (None, target):
                losses.add(k)
        assert s["modes"][m]["impact"]["methods"]["drain"]["loss_cases"] == sorted(
            losses
        )
        broken.update(losses)
    assert s["combined"]["methods"]["drain"]["loss_cases"] == sorted(broken)
    assert s["combined"]["methods"]["drain"]["gain"] == 0
    assert not s["advance"]
