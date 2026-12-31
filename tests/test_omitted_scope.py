from scripts import omitted_scope as r


def option(hits, drop=None, cap=False):
    return {
        "omitted": True,
        "T": hits > 0,
        "M": bool(drop and hits),
        "D": drop,
        "hits": hits,
        "periods": 10,
        "cap": cap,
    }


def test_rank_and_trigger_are_different():
    rows = {"sync": option(9, cap=None), "svc": option(3, True)}
    data = r.views(rows)["standalone"]
    assert data["trigger"]["picked"] == {"sync": "1"}
    assert data["comparable"]["picked"] == {"svc": "1"}
    assert data["server"]["picked"] == {"svc": "1"}


def test_available_revision_without_decrease():
    rows = {"svc": option(6, False)}
    both = r.views(rows)
    assert not both["matched"]["comparable"]["picked"]
    assert both["standalone"]["comparable"]["picked"] == {"svc": "1"}
    assert not both["standalone"]["M"]["picked"]


def test_ties_are_not_certain_hits():
    data = r.views({"x": option(4, True), "y": option(4, False)})
    packet = r.stats(
        {"k": data},
        {"k": {"cpu": ["x"], "omitted_targets": ["x"]}},
        "matched",
        "comparable",
    )
    assert packet["hits"] == "1/2" and not packet["certain"]


def test_existing_filter_counts():
    data = r.verified()
    a = data["summary"]["standalone"]
    assert not data["retain_direction"]
    assert a["M"]["certain"] == a["comparable"]["certain"]
    assert a["all"]["alerts"] == 9 and a["server"]["alerts"] == 4
